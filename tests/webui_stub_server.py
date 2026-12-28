#!/usr/bin/env python3
"""A stand-in for the web chat server, for the web app's tests and for
working on the app by hand. Standard library only.

It serves botcore/botcore/chat/webui/ under /chat/ and fakes the web front
end's HTTP API with made-up data held in memory: channels (a DM, the main,
scheduling and mail digest channels, a room and an archived room),
threads, a draft card with actions, a card with a select, a status line,
file messages and reactions. The event stream replays from Last-Event-ID
or ?since= and then pushes each new event; with neither it sends only
what happens next.

A post gets an echo (an eyes reaction, a bot reply, a check); a card
click is recorded in `clicks` and the card turns into a status line. A
press of an action that asks for a day (its `date`: min, max, proposed)
takes an ISO day within the range as its line, as the bot's check does;
any other is refused with 400 and the bot's words, recorded in
`refused_clicks`, as is a press `click_refusals[action id]` names. A
post that asks for a room ("open a room for X") gets a new room, named
from X, announced with a `channel` event, as the bot's reply says. An
upload takes one `file` part or several, as the bot does: the first
file's message carries the text, the others follow it in the same
thread, and `uploads` records each request. POST /api/intake (a drop with
no conversation chosen) starts a conversation in the EA channel and
answers it with the bot's receipts (`intake`), recorded in `intakes`.
`emit_bot` (or POST /_stub/emit) posts a bot message from outside, and
`--tick N` posts one every N seconds. `drop_streams` closes the open
streams (and can refuse the next ones); `streams` records how each stream
request asked to resume and the last event it `sent`. `--pair-token T`
makes every API route answer 401 until the browser pairs with T.
`relay_pairing=True` runs a relay that
pairs only through its own copy of the app (a bot with no public_url, on
this machine): /api/me says `relay`, `pairs` records each pairing,
`devices` are the paired devices "Add a device" lists, and `approvals`
records each Approve (with its `cards` choice). The Settings screen reads
`routing` (four made-up rows: one free, one under the keep floor, one
under the stakes floor and set apart, one under the chat floor) and
`settings_posts` records each Save; a value a row does not allow answers
400, as the bot's floors do. Its `simple` block (the one pick at the top)
is drawn again from the rows after each save, as the bot's simple_view
draws it: custom while a row runs on the owner's own model or is set
apart, and a line when `ready` leaves one model set up. Only with
`settings=True` does /api/me name the pages: `routing` and `notify` (a
list names some of them). The Notifications section reads `notify` (the
three switches and the quiet-hours choice) and `notify_posts` records each
change; a key or a value the bot would refuse answers 400 with its words.
`push=True` makes /api/me say that push works, with a made-up key and no
subscription, as a bot with the cryptography package does;
`subscriptions` is the list of browsers that get notifications
/api/push/subscriptions answers (none by default); `seen`
records each POST /api/push/seen (the thread a page shows), `subscribed`
each subscription the app posts, `sweeps` each POST
/api/push/unclosed, which answers the tags in `unclosed` once, and
`revokes` each Remove (POST /api/push/revoke), which drops that row.

`public_url` is the address /api/me names as the bot's own (none by
default): its links point there, as a bot's on the tailnet do while the
page runs at another address.

`handoff=True` (with relay_pairing) lets "Add a device" offer A computer:
/api/relay/status says `handoff` and names the website's copy of the app,
and POST /api/relay/handoff answers a made-up code and the address to open,
recorded in `handoffs`. `owner_routes` is what /api/me says of the owner's
routes ("all", "handoff" or "none"), beside `handoff`, as the bot says
both; left out, /api/me says neither.

A room's menu renames a room (PATCH /api/channels/<id> with a name),
gives it one of the bot's ROOM_COLORS (PATCH with a color; each room has
one, a new room the grid's first),
archives it and brings it back (POST .../archive, .../unarchive), and
mutes or unmutes a room or the digests (POST .../mute, .../unmute), each
answered with the room's row and sent as a `channel` event, as the bot
does; `room_changes` records each. A fixed place answers 400 (the EA
channel and the DM to a mute too), a name another room has 409. The
digests start muted, as the bot's do.

The room's row in /api/channels names its project ({"id", "name"}), as
the bot's room_projects does; a `channel` event and a change's answer
carry no project, as the bot's store gives them. A rename of a project
room renames its project too (project_rename, a name typed with spaces),
and a new room (add_room) is bound to its project in /api/channels. A
new topic posted in the EA channel whose words
hold a key of `hints` (by default "example project") answers with
`suggest`, that room, as the bot's project_hint does.

`serve_page(name, answer)` serves one more read-only Settings page
(/api/settings/<name>; /api/me names it) with that answer, or a refusal
for a (status, message) pair: `signin` (the AI services set up) and
`signin-live` (the link and the code of an AI sign-in that runs).
`debug` (True or False; None, the default, leaves both out) adds the
health room, with a made-up report in it, and the Debug mode switch in
the Settings menu (/api/me names `debug`). Its row carries `diagnostic`
in any mode, and `hidden` while debug is False, as the bot's does; a POST
to /api/settings/debug sets it, records the body in `debug_posts` and
sends the room's row as a `channel` event, as the bot does. Everything
and Recent leave its threads out in any mode.

`details` (True or False; None, the default, leaves it out) adds the
"Show agent and model details" switch to the Settings menu (/api/me names
`details`); a POST to /api/settings/details sets it and records the body in
`details_posts`. A bot reply carries `details_at` where its usage line or
tool trace begins, from the bot's own web_frontend.details_at.

`quick` (True or False; None, the default, leaves it out) adds the "Answer
done, cancel and try again at once" switch to the Settings menu (/api/me
names `quick`); a POST to /api/settings/quick sets it and records the body
in `quick_posts`.

`status` (a summary as the bot's status light gives it; None, the
default, answers /api/status with 404, as a bot without the light does)
serves the light: GET /api/status adds `details` (`status_details_ok`,
True by default, False as for a device away from home), GET
/api/status/<id> answers `status_details[id]` (a condition's id or a
history entry's key; 403 where details are refused), POST
/api/status/<id>/read ends a notice in the history as read, recorded in
`status_reads`, and POST /api/status/seen clears the summary's `news`,
counted in `status_seen`. `set_status` changes the summary and sends it
as a `light` event, as the bot's tick does.

`home` (Home as the bot builds it; None, the default, leaves /api/me's
`home` false and answers /api/home with 404, as a bot without Home does)
serves Home: GET /api/home records each ask's time zone and device in
`home_gets`; the Settings page `home` reads `home_settings` and records
each change in `home_posts`, and the page `week` (This week) answers
`week`. `set_home` changes Home and sends a `home` event, as the
bot's tick does. Beside Home, GET /api/settings/sky answers the sky's
settings (`sky`, SKY unless a test gives its own; False: a bot without
them) and POST changes them, each body in `sky_posts` (answered `sky_delay`
seconds later). With `transcripts` ({"folders": [{"path", "problem"}],
"auto_import"}), GET /api/settings/transcripts answers the watched folders
and POST makes one change (transcripts_change), each body in
`transcript_posts`. With `tidy` ({"mode", "last"}), GET /api/settings/tidy
answers the scratch-file tidy's switch and POST {"mode"} sets it, each body
in `tidy_posts`. With `unasked` ({"closes": [{"id", "title", "at", "why",
"state", "undo"}], "signals": [{"signal", "name", "hand", "now", "lines"}]}),
GET /api/settings/closed answers the Closed without asking page and POST
makes one change (unasked_change: {"undo": id} or {"signal", "hand"}), each
body in `unasked_posts`; POST /api/home/here
(the tile's "Where am I?") records each body in `heres`. POST
/api/home/commute (the commute card's prepare, start and Not today)
records each body in `commute_posts` and answers `commute_delay` seconds
later with `commute_answer(body)` (a test's own; {"ok": true} by default).

Home's items open in place (docs/webchat.md, Home): with `home_src` (a
function of the device's zone that gives home_screen.Sources, as
tests/home_fixtures.py makes them) the bot's own code answers, a
home_screen.Home over those sources on a stand-in front end: Home itself
(home_screen.build, less the choices that wait for their Undo), GET
/api/home/item (home_items.item, or `items[ref]` where a test set one;
recorded in `item_gets`, after `item_delay` seconds), POST /api/home/act
(Acts.act; `act_answers[choice]` where a test set one; each body in
`acts`; while a test holds `act_gate` cleared the answer waits after the
work, so a `home` event comes first), POST /api/home/undo (`undos`) and POST /api/home/deeper
(`deeper_posts`). The ledger's command lines it would run are recorded in
`ledger_runs`, never run; a draft posts a status line in Action requests,
a conversation is the stub's own post. A work case (`letters`, the made-up
letter cases letter_surface.load_cases gives; `work`, cases of any other
kind in the store's shape, as case_surface.load_cases gives them) is an
item of kind `letter` or `case` whose briefing is case_briefing's own
(state, start, step, its code-built lines and its steps through the case
card's answers) over the case as made, with no ledger: its stored
briefing is `case_stored` (None: none yet; a start writes `case_answer`
through case_briefing's check), and a step's answer is pressed through
Home's `hooks.letter` (recorded in `letter_presses`) or `hooks.case`
(`case_presses`).
Action requests' blocks carry `request_context[id]["briefing"]` as the bot
puts a case's briefing on its block. home_deeper's part is a stand-in
with no model (Stub._Deeper): an item's briefing is home_deeper.render's
text with its steps through home_deeper.offered, written ahead of the tap
unless `deeper_stored` is False, with the moment's lines first and
`stale` where `deeper_stale` is set; a start sets it working (a stale
one's text kept) and,
`deeper_delay` seconds later (never while it is None), `deeper_result`
(by default that briefing) with a `home-item` event; a kept item's reads
home_deeper's line for no local model.

`cards_in_thread=True` (with one_list) is Where you answer: in the
conversation (WebFrontend.cards_in_thread). Whatever it says, a gated card
a test posts in a conversation (not the DM) is listed in Action requests
as a link to it there (`elsewhere`, `place`) and counts in the DM's
`waiting`, as the bot lists it (WebStore._elsewhere).

`one_list=True` is the web chat's one list (WebFrontend.one_list): /api/me
says `one_list`, Action requests and its count leave out the card kinds
Home holds (HOME_KINDS, as action_requests.listed), Home's `hooks.close`,
`hooks.reopen` and `hooks.which` record each press in `home_presses`, and
Settings, Home, Where you answer sets it (`answers`). An opened item reads
its mail through `hooks.mail` from `mails` (conversation id: messages,
each read recorded in `mail_reads`); a note goes through `hooks.note`,
recorded in `note_presses` as (the item's info, the words), and is a
working note in `notes` (Sources.notes, which a test sets to its answer).
A meeting thread's fixed note (Reply with times, Send an invite) goes
through `hooks.tap`, recorded in `tap_presses` as (the item's info, which),
and is a working note with its `tap`, as the bot's _home_tap makes it.

A room for a new project (room_offers): the sources' `projects` are the
new projects as Home reads them, each marked with a room once the stub's
own registry (`roomed`, project ids) holds it, and the owner's Not now is
read from Home's store (`home_meta`), as Home.new_projects reads both.
Home's `hooks.room` records each press in `room_presses` and opens the
room once, as the bot's _open_project_channel does: `add_room`, its
`channel` event, and the project in `roomed`.

Find or ask: GET /api/find answers as the bot does (`find_or_ask`), ranked by
the bot's own rule (botcore.chat.find) over `finds`, the conversations'
first messages and the search's hits.

The owner's own actions: GET /api/search finds the messages that hold
every word of `q` (any case, anywhere in the text), newest first, with
the bot's row shape; POST /api/messages/<ch>/<id>/react toggles one of the
owner's five reactions (`owner_reactions`, apart from the bot's marks);
PATCH and DELETE /api/messages/<ch>/<id> edit and remove the owner's own
text message in its first 15 minutes, as the bot does. Each is recorded in
`owner_actions` and sent as a `reaction` or `update` event.

Read state is the stub's, as it is the bot's: a thread's unread count is
the bot's live messages after the latest of the channel's floor
(`floors`), the thread's read mark (`reads`) and the owner's last message
in the thread; the channel rows and each `channel` event carry the counts
per thread (`unread_threads`), their sum and `as_of`, the last event they
take in. Every channel starts read but the main one, whose weekly plan has
two unread replies. POST /api/channels/<ch>/threads/<key>/read moves the
thread's mark (never back, never past `upto`), with a `read` event when
the counts change, and is recorded in `read_posts`; `thread_gets` records
each GET of one thread, `list_gets` each GET of a channel's list.

Each thread can have a state (`states`, seeded with made-up ones in three
channels): the thread rows carry it, GET /api/needs lists the threads
that need the owner or wait, and POST /api/threads/<ch>/<key>/state sets
the owner's own (recorded in `state_posts`). `set_state` changes one as
the bot's rules would; each change is a `thread_state` event. A state
carries `stale` as the bot's stale shelf sets it; `add_stale` adds made-up
threads whose state is days old and on the shelf.

GET /api/everything pages Everything's list as the bot does
(WebStore.everything): the threads of the main channel and of each room
that is not archived (nor hidden), and Scheduling's that wait on the
owner, with Active now beside the first page; `everything_gets` records
each read's `before`.

GET /api/recent lists the latest conversations of every channel that is
neither archived nor muted, newest first, as the bot does (is_conversation:
a thread the owner wrote in, in a talk place, or a briefing the bot opened
in the main channel; in the DM only a thread the owner opened; never a
card's thread), with
`as_of`; `recent_gets` counts the reads. `names` maps a thread key to the
name the owner gave it, which its rows carry as `title`.

The DM is Action requests: it holds the requests (cards), its row carries
`waiting` (the cards whose buttons still act) and its thread rows `waiting`
each. A post to it starts a new conversation in the main channel, opened by
the bot's line that names the request, as the bot does. GET /api/needs
leaves out what waits on a tap: a thread in the DM the owner did not open,
a thread that opens with a card, and a state marked `tap`.

With `sign=True` (or `--sign`) it signs the app's files as the bot does
(web_bundle, which needs the cryptography package) and serves the signed
manifest at /chat/manifest.sig.json, and a relay pairing carries its
hash; `files_served` maps a file's name to the bytes served in its place,
as a server that changed it would. `brand` is /api/me's brand block
(docs/brand.md); with a `manifest` the stub serves that file with the
product's name, as the bot writes it.

`slow` holds answers back on purpose ("GET /settings/details": seconds,
or a list of them, one per request in order). With WEBUI_STRESS set
(stress_spec, tests/webui_stress.py) every request, answer and event
waits a seeded random time, as on a slow phone network.

    python3 tests/webui_stub_server.py [--port 8471] [--tick 5] [--pair-token T] [--sign]
"""
from __future__ import annotations

import argparse
import base64
import itertools
import json
import os
import random
import re
import threading
import sys
import time
from email.parser import BytesParser
from email.policy import HTTP
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, unquote, urlsplit

WEBUI = Path(__file__).resolve().parent.parent / "botcore" / "botcore" / "chat" / "webui"


def stress_spec(value: str | None = None) -> dict | None:
    """The browser tests' stress mode (CONTRIBUTING.md, Browser tests), read
    from WEBUI_STRESS: "<ms>[:<cpu>[:<seed>]]", or "1" for 250, 4 and 1.
    Each stub waits a seeded random 0 to <ms> milliseconds before it handles
    a request, before it answers one and before each event it sends, so
    answers and events land late and out of order as on a slow phone
    network; tests/webui_browser.py runs each page's CPU <cpu> times slower.
    None when the mode is off (unset, empty or "0")."""
    value = os.environ.get("WEBUI_STRESS", "") if value is None else value
    if value.strip() in ("", "0"):
        return None
    parts = (value.strip().split(":") + ["", "", ""])[:3]
    if value.strip() == "1":
        parts = ["", "", ""]
    try:
        return {"ms": float(parts[0] or 250), "cpu": float(parts[1] or 4), "seed": int(parts[2] or 1)}
    except ValueError:
        raise SystemExit(f"WEBUI_STRESS={value!r}: give <ms>[:<cpu>[:<seed>]], for example 250:4:7")


_STUBS = itertools.count()  # each stub's own random stream under one seed


def details_at(text: str) -> int | None:
    """Where a bot reply's details begin, as the bot's web front end says
    (botcore's web_frontend.details_at)."""
    import sys
    if str(WEBUI.parents[2]) not in sys.path:
        sys.path.insert(0, str(WEBUI.parents[2]))
    from botcore.chat.web_frontend import details_at as at
    return at(text)


def lock(card: dict | None) -> dict | None:
    """A card as the bot hands it to a page: `locked` on a gated kind
    (botcore's action_requests.lock), the app's only source for the lock."""
    import sys
    if str(WEBUI.parents[2]) not in sys.path:
        sys.path.insert(0, str(WEBUI.parents[2]))
    from botcore.chat.action_requests import lock as mark
    return mark(card)


def outcome_of(text: str | None) -> str:
    """A card's status line outcome, as the bot reads it (thread_state.outcome)."""
    import sys
    if str(WEBUI.parents[2]) not in sys.path:
        sys.path.insert(0, str(WEBUI.parents[2]))
    from botcore.chat.thread_state import outcome
    return outcome(text)


def _bot_path() -> None:
    """The bot's preprocessor/ and botcore/ on the import path."""
    import sys
    for d in (WEBUI.parents[3] / "preprocessor", WEBUI.parents[2]):
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))


def D():
    """home_deeper, whose lines, step filter and labels the stand-in uses."""
    _bot_path()
    import home_deeper
    return home_deeper


# The bot's room colors (web_frontend.ROOM_COLORS).
ROOM_COLORS = (
    "#56C1FF", "#73FDEA", "#88FA4E", "#FFF56D", "#FF968D", "#FF8AD8",
    "#00A2FF", "#16E7CF", "#61D836", "#FFD932", "#FF644E", "#FF42A1",
    "#0076BA", "#00AB8E", "#1DB100", "#FEAE00", "#EE220C", "#D31876",
    "#004D80", "#006C65", "#017100", "#F27200", "#B51800", "#970E53",
    "#FFFFFF", "#D6D5D5", "#929292", "#5E5E5E", "#000000")
BASE = "/chat"
# The sky's settings as a bot with Home and no place saved answers them (sky.page).
SKY = {"sky": "sky", "temp": "F", "wind": "mph", "scenery": "match", "still": False, "follow": True, "following": "",
       "matched": "Matched to your place: City.", "place": None,
       "sceneries": [{"id": "mountain", "name": "Mountains"}, {"id": "city", "name": "City"},
                     {"id": "desert", "name": "Desert"}, {"id": "coast", "name": "Coast"}],
       "note": "Until you save your place, the sky is the one near Denver, with no weather."}

TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".webmanifest": "application/manifest+json",
         ".svg": "image/svg+xml", ".png": "image/png"}
# The policy the real server is expected to send: nothing inline, nothing
# from elsewhere. The app must work under it.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")

DM, MAIN, SCHED, ROOM, OLD, DIGEST = "stream:7", "stream:9", "stream:11", "r1", "r2", "digests"
# The card kinds Home holds with one list (botcore's action_requests.HOME_KINDS).
HOME_KINDS = frozenset({"replies", "close", "closed", "letter", "letter_ask", "case", "case_ask"})
HEALTH = "r3"  # the health room, with `debug`
# The install /api/relay/status names; a pairing link for another is refused.
STUB_INSTALL = "a" * 26
STUB_BOT_PUBLIC = "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE"  # 32 bytes of 1, base64url
STUB_CLIENT_KEY = "c" * 43
STUB_BUNDLE = "b" * 64  # a made-up hash of the bot's signed app bundle, when it signs none
STUB_HOSTED = "https://app.example.org/"  # the website's copy of the app a handoff names
STUB_HANDOFF_PAIRING = "7" * 32  # the pairing id behind the made-up handoff code
WEEKLY = "stream:9:topic:weekly%20plan"
# A briefing's opening line, as the bot's push policy reads its title.
BRIEFING = re.compile(r"^\W*(?::[a-z0-9_+-]+:\W*)?(?:morning briefing|afternoon update)\b", re.I)
ROOM_ASK = re.compile(r"^\s*open a (?:channel|room) for (?P<name>.+?)\s*$", re.I)
NOTIFY = {"briefings": True, "replies": True, "rooms": True, "quiet": "queue"}
NOTIFY_NAMES = {"briefings": "Briefings", "replies": "Replies", "rooms": "Rooms"}
STUB_VAPID = base64.urlsafe_b64encode(b"\x04" + bytes(range(64))).rstrip(b"=").decode()
ROUTING = {
    "local": {"configured": True, "model": "local-27b", "reachable": True, "detail": "Answered 2 min ago."},
    "source": "routing.json", "values": ["local", "hosted", "auto"],
    "hosted_values": ["claude", "codex"], "hosted_names": {"claude": "Claude", "codex": "Codex"},
    "hosted_default": "codex", "hosted_default_set": True,
    "presets": [{"name": "private", "label": "Private", "note": "Mail work on your own model.", "builtin": True},
                {"name": "claude", "label": "All Claude", "note": "Claude does every task.", "builtin": True},
                {"name": "codex", "label": "All Codex", "note": "Codex does every task.", "builtin": True}],
    "preset_now": "",
    "rows": [
        {"task": "drafting", "label": "Writing replies", "what": "Writes email replies in your voice.",
         "value": "auto", "allowed": ["local", "hosted", "auto"], "locked": False, "floor": "",
         "hosted": "claude", "hosted_name": "the model that runs the turn", "hosted_allowed": ["claude"], "hosted_source": "fixed",
         "hosted_note": "On Claude or Codex: the model that asks for the reply writes it.",
         "help": "Writes the text of an email reply in your voice. Nothing goes out until you tap Send.",
         "effective": "local", "runs_on": "your own model", "why": "Auto picked your own model"},
        {"task": "mail", "label": "Reading your mail", "what": "Reads each new message and notes what it asks for.",
         "value": "auto", "allowed": ["local", "auto"], "locked": False,
         "floor": "Claude and Codex are off here while you keep some mail away from hosted models (a domain, an address "
                  "or admissions mail), so that mail never reaches them.",
         "hosted": "claude", "hosted_name": "the model that runs the turn", "hosted_allowed": ["claude"], "hosted_source": "fixed", "hosted_note": "",
         "help": "When a new email comes in, Tacitus reads it once and writes a short note.",
         "effective": "local", "runs_on": "your own model", "why": "Auto picked your own model"},
        {"task": "review", "label": "Checking its own work", "what": "Checks that briefing items are still open.",
         "value": "hosted", "allowed": ["hosted"], "locked": True,
         "floor": "Always Claude or Codex: these are judgment calls.",
         "hosted": "claude", "hosted_name": "Claude", "hosted_allowed": ["claude", "codex"], "hosted_source": "override",
         "hosted_note": "", "effective": "hosted", "runs_on": "Claude",
         "why": "these are judgment calls, so your own model never makes them"},
        {"task": "chat", "label": "Talking with you", "what": "Answers you in the chat.",
         "value": "auto", "allowed": ["hosted", "auto"], "locked": False, "not_yet": True,
         "floor": "Your own model does not hold up in conversation yet. Talking with you and "
                  "finding meeting times stay on Claude or Codex for now.",
         "hosted": "codex", "hosted_name": "Codex", "hosted_allowed": ["claude", "codex"], "hosted_source": "default",
         "hosted_note": "Codex cannot open web links, Drive, GitHub or Overleaf on this computer, "
                        "because mail mediation is off. Setup turns it on.",
         "effective": "hosted", "runs_on": "Codex", "why": "Auto picked Codex"},
    ],
}
STUB_NAMES = {"claude": "Claude", "codex": "Codex"}
# A deeper briefing as home_deeper keeps one (its text from home_deeper.render, its steps in the model's
# own form): what the stand-in for home_deeper serves (Stub._Deeper).
DEEPER_STEPS = [{"id": "s1", "kind": "draft_reply", "params": {"say": "Thursday at 2:00 works for me. The room is held."}},
                {"id": "s2", "kind": "wait_until", "params": {"date": ""}},
                {"id": "s3", "kind": "mark_done", "params": {}}]
DEEPER_SECTIONS = {"history": ["The thread has three messages.", "The last one asks for a date before Friday."],
                   "stakes": ["The seminar room is held for you until Friday noon."],
                   "unknown": ["Whether the others can come on Thursday."]}


def simple(routing: dict, ready: dict | None = None) -> dict:
    """The one pick at the top for `routing`, as model_routing.simple_view
    words it; `ready` ({model: set up}) defaults to both set up."""
    ready = {m: True for m in STUB_NAMES} | (ready or {})
    pick, up = routing["hosted_default"], [m for m in STUB_NAMES if ready[m]]
    line = ""
    if len(up) == 1:
        down = [STUB_NAMES[m] for m in STUB_NAMES if not ready[m]][0]
        line = (f"{STUB_NAMES[up[0]]} does the work. {down} is not set up on this computer." if up[0] == pick else
                f"{STUB_NAMES[pick]} is picked, but it is not set up on this computer. {STUB_NAMES[up[0]]} does the work until it is.")
    clauses = (["run on your own model"] if any(r["effective"] in ("local", "mixed") for r in routing["rows"]) else []) \
        + (["have their own pick"] if any(r["hosted_source"] == "override" for r in routing["rows"]) else [])
    some = " or ".join(clauses)
    return {"model": pick, "choices": [{"model": m, "name": n, "ready": ready[m]} for m, n in STUB_NAMES.items()],
            "line": line, "custom": bool(clauses),
            "custom_line": f"Custom settings are on. Some tasks {some}. A pick here changes only the tasks that follow it."
            if clauses else ""}


ROUTING["simple"] = simple(ROUTING)


def _b64(data: str | bytes) -> str:
    raw = data.encode() if isinstance(data, str) else data
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


# Find or ask's rows that no Home lists: a row that waits on someone, a row
# closed last week, and the people on the open rows.
FIND_EXTRA = [
    {"kind": "item", "ref": "item:task-travel", "title": "Travel budget estimate", "detail": "Waiting on Pat Example",
     "state": "waiting", "on_home": False, "rank": 1},
    {"kind": "item", "ref": "closed:old-permit", "title": "Parking permit renewal", "detail": "", "state": "closed",
     "on_home": False, "rank": 0, "at": time.time() - 6 * 86400, "by": "tacitus"},
    {"kind": "person", "title": "Pat Example", "detail": "2 open to-dos", "rank": 2},
    {"kind": "person", "title": "Alex Kim", "detail": "1 open to-do", "rank": 1},
]


class Stub:
    """The in-memory store: channels, messages, files and the event log."""

    def __init__(self, tick: float = 0.0, pair_token: str | None = None, echo: bool = True,
                 sign: bool = False, relay_pairing: bool = False, settings: bool | list = False,
                 push: bool = False, handoff: bool = False, owner_routes: str | None = None,
                 subscriptions: list | None = None, public_url: str | None = None,
                 rooms: bool | None = None, claude: bool | None = None, debug: bool | None = None, status: dict | None = None,
                 home: dict | None = None, details: bool | None = None, home_src=None,
                 one_list: bool = False, sky: dict | bool | None = None, brand: dict | None = None,
                 cards_in_thread: bool = False, quick: bool | None = None, transcripts: dict | None = None,
                 tidy: dict | None = None, unasked: dict | None = None):
        self.cond = threading.Condition()
        # /api/me's `brand` (docs/brand.md): None leaves it out, as a bot from before it did. With a
        # `manifest` the stub serves that file as the bot writes it: the app's web manifest with the
        # product's name.
        self.brand = brand
        self.stress = stress_spec()
        self.rng = random.Random(f"{self.stress['seed']}:{next(_STUBS)}") if self.stress else None
        # Answers held back on purpose: "METHOD /api-path-prefix" -> the seconds an answer waits once the
        # stub has done what the request asked (its record, its event), as a slow network delivers it; a
        # list holds one wait per request, in order (then none).
        self.slow: dict[str, float | list] = {}
        self.status = status
        self.home = home
        # One list (WebFrontend.one_list): Action requests and its count
        # leave out the kinds Home holds; /api/me says so; Home's hooks for a
        # close proposal, a close note and a "which one" question record.
        self.one_list = one_list
        self.home_presses: list[tuple] = []
        self.home_gets: list[dict] = []
        # Where you answer: in the conversation (WebFrontend.cards_in_thread), which a
        # one-list stub starts with only when a test asks (`cards_in_thread`).
        self.cards_in_thread = bool(one_list and cards_in_thread)
        self.home_settings = {"briefing": "both",
                              **({"answers": "thread" if self.cards_in_thread else "home"} if one_list else {})}
        self.home_posts: list[dict] = []
        # This week (Settings, /api/settings/week): the lines a bot with Home answers, made up.
        self.week = {"lines": ["Last week 12 of 15 finished items closed without you having to tell Tacitus."],
                     "patterns": ["Budget memo for the lab has waited 12 days; 31 items made after it have closed."]}
        self.items: dict[str, dict] = {}
        self.item_gets: list[str] = []
        self.item_delay = 0.0
        self.acts: list[dict] = []
        self.act_answers: dict[str, dict] = {}
        self.act_gate = threading.Event()  # cleared, an answer to a Home choice waits until a test sets it again
        self.act_gate.set()
        self.undos: list[dict] = []
        self.ledger_runs: list[tuple] = []
        self.deeper_posts: list[str] = []
        self.deeper_delay: float | None = 0.3
        self.deeper_stored = True  # an item's deeper briefing written ahead of the tap; False: none yet
        self.deeper_stale = False  # True: the stored one is older than its thread (the app asks for a new one)
        self.deepers: dict[str, dict] = {}  # each item's, as home_deeper keeps its job
        self.home_meta: dict[str, dict] = {}  # Home's own store (WebStore.home_get / home_set)
        self.letters: list[dict] = []  # letter cases (made-up), as letter_surface.load_cases gives them
        self.case_stored: dict | None = None  # a case's stored briefing (case_briefing's record)
        self.case_answer: dict | None = None  # the model's answer a start writes
        self.letter_presses: list[tuple] = []  # Home's hooks.letter: (case, answer, place, words)
        self.work: list[dict] = []  # cases of other kinds (made-up), in the store's shape
        self.questions: list[dict] = []  # open "which one was it?" questions (cases.questions, kind part)
        self.case_presses: list[tuple] = []  # Home's hooks.case: (case, answer, part, words)
        self.mails: dict[str, list] = {}  # one list: each mail thread's messages (Hooks.mail)
        self.mail_reads: list[str] = []
        self.notes: list[dict] = []  # one list: the notes and their turns (Sources.notes)
        self.note_presses: list[tuple] = []  # Home's hooks.note: (item info, words)
        self.tap_presses: list[tuple] = []  # Home's hooks.tap: (item info, "times" or "invite")
        self.roomed: set = set()  # the projects with a room, as the room registry holds them
        self.room_presses: list[str] = []  # Home's hooks.room: the project ids
        # The sky's part of Home's Settings page (/api/settings/sky): beside
        # Home, as the bot registers it (`sky` False: a bot without it), each
        # change in `sky_posts`; the tile's "Where am I?" (POST
        # /api/home/here) in `heres`.
        self.sky = (dict(SKY) if sky is None and (home is not None or home_src is not None)
                    else (dict(sky) if sky else None))
        self.sky_posts: list[dict] = []
        self.sky_delay = 0.0  # seconds before a save of the sky's settings is answered
        self.heres: list[dict] = []
        self.commute_posts: list[dict] = []
        self.commute_delay = 0.0
        self.commute_answer = None
        self.real = self._real_home(home_src) if home_src else None
        self.home_src = home_src
        if self.real is not None and home is None:
            self.home = home = self.real_payload()
        self.status_details: dict[str, dict] = {}
        self.status_details_ok = True
        self.status_reads: list[str] = []
        self.status_gets = 0
        self.status_seen = 0
        self.public_url = public_url
        # /api/me's `rooms`: None leaves it out, as a bot from before it did
        self.rooms = rooms
        # /api/me's `claude` (Claude is set up on the computer): None leaves it out, as such a bot does
        self.claude = claude
        self.handoff = handoff
        self.owner_routes = owner_routes
        self.handoffs: list[dict] = []
        self.settings = (["notify", "routing"] if settings is True else list(settings or []))
        self.debug = debug
        self.debug_posts: list[dict] = []
        if debug is not None:
            self.settings.append("debug")
        if home is not None:
            self.settings += ["home", "week"]
        self.details = details
        self.details_posts: list[dict] = []
        if details is not None:
            self.settings.append("details")
        self.quick = quick
        self.quick_posts: list[dict] = []
        if quick is not None:
            self.settings.append("quick")
        # The watched transcript folders' page (/api/settings/transcripts): None, a bot without it.
        self.transcripts = dict(transcripts, folders=list(transcripts.get("folders") or [])) if transcripts is not None else None
        self.transcript_posts: list[dict] = []
        if transcripts is not None:
            self.settings.append("transcripts")
        # The scratch-file tidy's switch (/api/settings/tidy), beside Home's page: None, a bot without it.
        self.tidy = dict(tidy) if tidy is not None else None
        self.tidy_posts: list[dict] = []
        if tidy is not None:
            self.settings.append("tidy")
        self.pages: dict[str, dict | tuple] = {}
        self.page_posts: list[tuple[str, dict]] = []    # what the app sent to such a page
        self.on_page_post = None                        # called with (name, body); its answer, else the page's own
        # Closed without asking (/api/settings/closed): None, a bot without it.
        self.unasked = json.loads(json.dumps(unasked)) if unasked is not None else None
        self.unasked_posts: list[dict] = []
        if unasked is not None:
            self.settings.append("closed")
        self.push = push
        self.subscriptions = list(subscriptions or [])
        self.routing = json.loads(json.dumps(ROUTING))
        self.ready: dict = {}  # {model: set up} for the pick at the top; both by default
        self.settings_posts: list[dict] = []
        self.notify = dict(NOTIFY)
        self.notify_posts: list[dict] = []
        # The signed bundle of WEBUI (web_bundle.Bundle) when `sign`; the
        # bytes served in place of a file, by name; and the status a proxy in
        # front of the bot answers for a file while the bot restarts
        # (tailscale serve says 502), by name: always, or with a list one per
        # request in order, then the file.
        self.bundle = None
        self.files_served: dict[str, bytes] = {}
        self.files_down: dict[str, int | list[int]] = {}
        if sign:
            import sys
            sys.path.insert(0, str(WEBUI.parents[2]))
            from botcore.chat import relay_crypto, web_bundle
            self.bundle = web_bundle.Bundle(WEBUI, relay_crypto.signing_keypair()[0])
        self.pair_token = pair_token
        self.relay_pairing = relay_pairing
        self.pairs: list[dict] = []
        self.devices: list[dict] = []
        self.approvals: list[dict] = []
        self.diags: list[dict] = []  # what the app reported under /diag
        self.seen: list[dict] = []  # each POST /api/push/seen body
        self.subscribed: list[dict] = []  # each POST /api/push/subscribe body
        self.sweeps: list[dict] = []  # each POST /api/push/unclosed body
        self.unclosed: list[str] = []  # the tags the next sweep answers
        self.revokes: list[dict] = []  # each POST /api/push/revoke body
        self.echo = echo
        self.closed = False
        self.answering = 0  # requests being answered now (close waits for them)
        self.seq = 0
        self.eseq = 0
        self.messages: list[dict] = []
        self.events: list[tuple[int, str, dict]] = []
        self.files: dict[str, tuple[str, str, bytes]] = {}
        self.clicks: list[dict] = []
        # The passkey for Send: `passkey` is /api/settings/passkey's answer (a
        # test names "passkey" in `settings` too) and `passkey_posts` what the
        # app posted to it; with `proof_ask` set, a press with no `proof` is
        # answered 428 with it, as the bot answers a send that needs the
        # owner's device.
        self.passkey: dict = {"gate": True, "passkeys": 0, "pending": None, "challenge": "c3R1Yi1jaGFsbGVuZ2U",
                              "user": {"id": "b3duZXI", "name": "owner"},
                              "command": "sudo bash deploy/enable-graph-gate.sh --passkey"}
        self.passkey_posts: list[dict] = []
        self.item_threads: dict = {}   # an item's key -> (channel, thread) of its one conversation (Stub._note)
        self.proof_ask: dict | None = None
        # /api/me's `passkeys`: [{"origin"}], where the bot remembers the gate's passkeys to work, and its `apps`: the
        # app's address at each origin it runs at (none of either by default)
        self.passkey_addresses: list[dict] = []
        self.app_addresses: list[str] = []
        # The day pass: a signed press is answered with `day_pass` when one
        # is set; a press that carries another pass is answered 428 with
        # `pass_ended` and its pass kept in `passes_refused`.
        self.day_pass: str = ""
        self.passes_refused: list[str] = []
        # Each press the bot refused, as web_action refuses one: (action id, its body, the words). A day out of a
        # date action's range is refused, as the bot's check does; `click_refusals[action id]` refuses any other.
        self.refused_clicks: list[tuple] = []
        self.click_refusals: dict[str, str] = {}
        self.modal_views: dict[str, dict] = {}  # action id -> the window its click opens
        self.modal_saves: list[dict] = []       # each window saved: its trigger and values
        self.posts: list[dict] = []
        # Settings, Pair a browser and Paired browsers: None leaves /api/me's `pair_codes` out; a list is the
        # browsers paired with a one-time code, each code made is counted, and each Remove recorded.
        self.paired: list[dict] | None = None
        # True: this browser signed in with a one-time code (/api/me's `code_paired`).
        self.code_paired = False
        self.pair_codes_made = 0
        self.paired_removed: list[str] = []
        self.post_taps: list[bool] = []  # each message POST: whether the app marked it a tap
        self.uploads: list[dict] = []  # each POST .../files: its text, thread key, nonce and (name, bytes) per file
        self.intakes: list[dict] = []  # each POST /api/intake: its text, nonce and (name, bytes) per file
        self.owner_actions: list[dict] = []  # each search, find, reaction, edit and removal
        self.finds: list[dict] | None = None  # Find or ask's to-dos and people; None: Home's items and FIND_EXTRA
        # (channel, thread key) -> {"state", "by", "reason", "at"}
        self.states: dict[tuple[str, str], dict] = {}
        self.state_posts: list[dict] = []
        self.room_changes: list[dict] = []
        self.old: set[int] = set()  # the seqs of history rows
        self.floors: dict[str, int] = {}  # channel -> the seq every message up to is read
        self.reads: dict[tuple[str, str], int] = {}  # (channel, thread key) -> its read mark
        self.read_posts: list[dict] = []  # each POST .../read: channel, thread key and body
        self.thread_gets: list[tuple[str, str]] = []  # each GET of one thread
        self.list_gets: list[str] = []  # each GET of a channel's list of threads: the channel
        self.everything_gets: list[int | None] = []  # each GET of Everything's list: its `before`
        self.recent_gets = 0
        self.requests_gets = 0
        self.reply_flow = False  # a Replies row answered goes as the bot's web path goes (reply_answered)
        self.reply_delay = 0.6
        self.reply_hold = threading.Event()  # cleared, the draft waits until a test sets it again
        self.reply_hold.set()
        self.request_context: dict[str, dict] = {}  # message id -> {"project", "due", "starts"}
        # The room a new topic in the EA channel names (WebFrontend.room_hint): words -> room id; the answer to a
        # post of a new topic whose text holds the words carries `suggest`, as the bot's does.
        self.hints: dict[str, str] = {"example project": ROOM}
        self.tags: dict[str, str] = {}  # message id -> the tag it was posted under (a Replies row)
        self.names: dict[str, str] = {}  # thread key -> the name the owner gave it
        # Each stream request: its Last-Event-ID header and its ?since=.
        self.streams: list[dict] = []
        self.refuse_streams = 0
        self.refuse_posts = 0   # the next sends answer 503, as a restarting host does
        self.refused_posts: list = []
        self.post_nonces: list = []   # one per post, the browser's nonce or None
        self.generation = 0
        self.frozen = -1  # freeze_streams(): the streams up to this generation say nothing more and stay open
        self.ping_s = 15.0
        self.channels = {
            DM: {"id": DM, "name": "", "kind": "dm", "archived": False},
            MAIN: {"id": MAIN, "name": "ea", "kind": "main", "archived": False},
            SCHED: {"id": SCHED, "name": "ea-scheduling", "kind": "sched", "archived": False},
            ROOM: {"id": ROOM, "name": "ea-example-project", "kind": "room", "archived": False,
                   "description": "A made-up project room", "color": "#0076BA",
                   "project": {"id": "example-project", "name": "Example project"}},
            OLD: {"id": OLD, "name": "ea-old-project", "kind": "room", "archived": True, "color": "#929292"},
            DIGEST: {"id": DIGEST, "name": "Mail digests", "kind": "digest", "archived": False,
                     "muted": True},
        }
        if debug is not None:
            self.channels[HEALTH] = {"id": HEALTH, "name": "ea-health", "kind": "room",
                                     "archived": False, "muted": False, "color": "#5E5E5E"}
        self.seeded = 0
        self._seed()
        # The seed's own cards in Ask Tacitus stand for cards from before a card lived in its conversation:
        # Action requests lists only those a test posts (elsewhere).
        self.seeded = self.seq
        if debug is not None:
            self.add(HEALTH, ":broom: Reconcile: 12 rows in 3 groups.")
        if tick > 0:
            threading.Thread(target=self._ticker, args=(tick,), daemon=True).start()

    def bundle_hash(self) -> str:
        """The hash a pairing link carries: the signed bundle's, else a made-up one."""
        return self.bundle.hash if self.bundle else STUB_BUNDLE

    # store

    def add(self, channel: str, text: str = "", *, author: str = "bot", kind: str = "message",
            thread_key: str | None = None, card: dict | None = None, file: dict | None = None,
            reactions: list | None = None, at: float | None = None, event: str | None = None,
            history: bool = False) -> dict:
        """A message; `history` makes it a row copied from the past, which
        never counts as unread."""
        with self.cond:
            self.seq += 1
            now = at or time.time()
            m = {"seq": self.seq, "channel": channel, "id": f"w{self.seq}",
                 "thread_key": thread_key or f"t{self.seq}", "author": author, "kind": kind,
                 "text": text, "card": lock(card), "file": file, "reactions": list(reactions or []),
                 "owner_reactions": [], "deleted": False, "posted_at": now, "updated_at": now}
            if author == "bot" and kind == "message" and text:
                at = details_at(text)
                if at is not None:
                    m["details_at"] = at
            self.messages.append(m)
            if history:
                self.old.add(m["seq"])
            if event:
                self._event(event, m)
            return m

    def counts(self, channel: str) -> dict:
        """The channel's read state as the bot's rows and `read` events
        carry it: the unread count of each thread that has one, their sum,
        and `as_of`, the last event they take in."""
        out: dict[str, int] = {}
        with self.cond:
            for m in self.messages:
                if m["channel"] != channel or m["author"] != "bot" or m["seq"] in self.old:
                    continue
                tk = m["thread_key"]
                mine = [x["seq"] for x in self.thread(channel, tk)
                        if x["author"] == "owner" and x["seq"] not in self.old]
                if m["seq"] > max([self.floors.get(channel, 0), self.reads.get((channel, tk), 0), *mine]):
                    out[tk] = out.get(tk, 0) + 1
            return {"as_of": self.eseq, "unread": sum(out.values()), "unread_threads": out}

    def channel_row(self, cid: str) -> dict:
        """A channel's row as /api/channels and a `channel` event give it."""
        last = max((m["posted_at"] for m in self.messages if m["channel"] == cid), default=None)
        hidden = ({"diagnostic": True, **({"hidden": True} if self.debug is False else {})}
                  if cid == HEALTH else {})
        waiting = ({"waiting": sum(self.waiting(cid).values()) + sum(1 for j in self.elsewhere() if j["waiting"])}
                   if self.channels[cid]["kind"] == "dm" else {})
        return {**self.channels[cid], "last_at": last, **self.counts(cid), **hidden, **waiting}

    def unasked_page(self) -> dict:
        return {"days": 30, "more": 0, "on": True, **self.unasked}

    def unasked_change(self, body: dict) -> tuple[int, dict]:
        """One change on the Closed without asking page, as the bot's page
        answers it: Not done on a close that stands, or a hand on one kind."""
        c = self.unasked
        if set(body) == {"undo"}:
            hit = next((x for x in c["closes"] if x["id"] == body["undo"] and x["undo"]), None)
            if hit is None:
                return 400, {"error": "It changed since you opened this page. Nothing was done."}
            hit.update(undo=False, state="You opened it again")
            c["closes"].sort(key=lambda x: not x["undo"])
            return 200, {**self.unasked_page(), "saved": True,
                         "said": "Not done. Tacitus holds it for a week, or until something changes."}
        sig = next((x for x in c["signals"] if x["signal"] == body.get("signal")), None)
        if set(body) == {"signal", "hand"} and sig is not None and body["hand"] in ("ask", "quiet", "auto"):
            quiet = body["hand"] == "quiet"
            sig.update(hand=body["hand"], now="Closes without asking" if quiet else "Asks you first",
                       lines=["Closes without asking now. You agreed with 4 of its last 4." if quiet
                              else "Asks you first, because you set it. You agreed with 4 of its last 4."
                              if body["hand"] == "ask" else sig["lines"][0]])
            return 200, {**self.unasked_page(), "saved": True, "said": "Saved."}
        return 400, {"error": "Tacitus knows no such kind of evidence to set."}

    def transcripts_change(self, body: dict) -> tuple[int, dict]:
        """One change to the watched folders, as transcript_watch.WebSettings
        makes it: (status, the page or the refusal). A path that is not a full
        one, or one with a hidden part, is refused in the bot's words."""
        t, (key, value) = self.transcripts, (next(iter(body.items())) if len(body) == 1 else ("", None))
        if key == "add" and isinstance(value, str) and value.strip():
            path = value.strip()
            if not path.startswith(("/", "~")):
                return 400, {"error": "Give the folder's full path, such as ~/Documents/Zoom."}
            if any(p.startswith(".") for p in path.split("/")[1:]):
                return 400, {"error": "That is a hidden folder. Name a folder you can see in Finder or Files."}
            if path not in [f["path"] for f in t["folders"]]:
                t["folders"].append({"path": path, "problem": ""})
        elif key == "remove" and isinstance(value, str):
            t["folders"] = [f for f in t["folders"] if f["path"] != value]
        elif key == "auto" and isinstance(value, bool):
            t["auto_import"] = value
        else:
            return 400, {"error": "Name a folder to add or remove, or pick how new transcripts come."}
        return 200, {**t, "max": 10, "saved": True}

    def channel_event(self, cid: str) -> dict:
        """A channel's `channel` event: its row with no `project`, as the
        bot's store emits it (only /api/channels adds the room's project)."""
        return {k: v for k, v in self.channel_row(cid).items() if k != "project"}

    def waiting(self, channel: str) -> dict:
        """{thread key: its cards whose buttons still act}, as the bot counts
        them: a card with an action or a select and no undo mark."""
        out: dict[str, int] = {}
        for m in self.live_cards(channel):
            out[m["thread_key"]] = out.get(m["thread_key"], 0) + 1
        return out

    def live_cards(self, channel: str) -> list[dict]:
        """The channel's cards whose buttons still act, oldest first (WebStore._live_cards)."""
        return [m for m in self.messages if m["channel"] == channel and m["kind"] == "card" and not m["deleted"]
                and ((m.get("card") or {}).get("actions") or (m.get("card") or {}).get("select"))
                and not (m.get("card") or {}).get("undo")
                and not (self.one_list and (m.get("card") or {}).get("kind") in HOME_KINDS)]

    def set_details(self, body) -> tuple[int, dict]:
        """Show agent and model details as the bot saves it."""
        self.details_posts.append(body)
        if not isinstance(body, dict) or set(body) != {"on"} or not isinstance(body["on"], bool):
            return 400, {"error": "Show agent and model details takes on or off."}
        self.details = body["on"]
        return 200, {"on": self.details, "saved": True}

    def set_quick(self, body) -> tuple[int, dict]:
        """The quick answers' switch as the bot saves it."""
        self.quick_posts.append(body)
        if not isinstance(body, dict) or set(body) != {"on"} or not isinstance(body["on"], bool):
            return 400, {"error": "Answer done, cancel and try again at once takes on or off."}
        self.quick = body["on"]
        return 200, {"on": self.quick, "saved": True}

    def set_debug(self, body) -> tuple[int, dict]:
        """Debug mode as the bot saves it: (status, the page's answer), and
        the health room's row with its `hidden` as a `channel` event."""
        self.debug_posts.append(body)
        if not isinstance(body, dict) or set(body) != {"on"} or not isinstance(body["on"], bool):
            return 400, {"error": "Debug mode takes on or off."}
        with self.cond:
            self.debug = body["on"]
            self.eseq += 1
            self.events.append((self.eseq, "channel", {**self.channel_row(HEALTH),
                                                       "hidden": not self.debug}))
            self.cond.notify_all()
        return 200, {"on": self.debug, "saved": True}

    def mark_read(self, channel: str, key: str, upto: int | None = None) -> dict | None:
        """The owner read a thread: its mark moves to its newest message (or
        `upto`, when older), never back, with a `read` event when that
        changes the channel's counts."""
        with self.cond:
            rows = self.thread(channel, key)
            if not rows:
                return None
            to = rows[-1]["seq"] if upto is None else min(upto, rows[-1]["seq"])
            before = self.counts(channel)["unread_threads"]
            if to > max(self.reads.get((channel, key), 0), self.floors.get(channel, 0)):
                self.reads[(channel, key)] = to
            out = {"channel": channel, "thread_key": key, **self.counts(channel)}
            if out["unread_threads"] != before:
                self.eseq += 1
                self.events.append((self.eseq, "read", out))
                self.cond.notify_all()
            return out

    def mark_channel_read(self, channel: str) -> dict:
        """Mark all as read: the channel's floor rises to its newest message,
        with a `read` event (`thread_key` "")."""
        with self.cond:
            self.floors[channel] = max([m["seq"] for m in self.messages if m["channel"] == channel]
                                       + [self.floors.get(channel, 0)])
            out = {"channel": channel, "thread_key": "", **self.counts(channel)}
            self.eseq += 1
            self.events.append((self.eseq, "read", out))
            self.cond.notify_all()
            return out

    def _event(self, typ: str, m: dict) -> None:
        self.eseq += 1
        self.events.append((self.eseq, typ, self.view(m)))
        self.cond.notify_all()

    def change(self, m: dict, typ: str, **fields) -> None:
        with self.cond:
            m.update({"updated_at": time.time(), **fields})
            self._event(typ, m)

    def serve_page(self, name: str, answer: dict | tuple) -> None:
        if name not in self.settings:
            self.settings.append(name)
        self.pages[name] = answer

    def set_status(self, summary: dict) -> None:
        """The status light's new summary, sent as a `light` event; each one
        newer than the last (`as_of`), as each tick's summary is."""
        with self.cond:
            last = (self.status or {}).get("as_of") or 0
            summary = {**summary, "as_of": max(float(summary.get("as_of") or 0), last + 1)}
            self.status = summary
            self.eseq += 1
            self.events.append((self.eseq, "light", dict(summary)))
            self.cond.notify_all()

    def set_home(self, payload: dict) -> None:
        """Home's new payload, and a `home` event, as the bot's tick sends."""
        with self.cond:
            self.home = payload
            self.eseq += 1
            self.events.append((self.eseq, "home", {"at": time.time()}))
            self.cond.notify_all()

    class _FE:
        """The web front end as home_screen.Home and home_items read it: the
        stub's messages, Home's store, and a conversation the stub posts."""
        owner_id, main_channel = "owner", MAIN

        def __init__(self, stub):
            self.stub, self.cfg, self.store = stub, {}, self

        @property
        def one_list(self):
            return self.stub.one_list

        def home_get(self, name):
            return json.loads(json.dumps(self.stub.home_meta.get(name) or {}))

        def home_set(self, name, value):
            self.stub.home_meta[name] = json.loads(json.dumps(value))

        def message(self, channel, mid):
            return self.stub.find(channel, mid)

        def channel(self, cid):
            return self.stub.channels.get(cid)

        def dm_channel(self, user):
            return DM

        def rooms_on(self):
            return False  # no project room: the ledger is never read for one

        def home_changed(self):
            self.stub.set_home(self.stub.real_payload())

        def home_item_emit(self, ref):
            self.stub.emit_item(ref)

        def web_message(self, channel, text, thread_key, nonce=None, **marks):
            m = self.stub.post(channel, text, thread_key)
            return {"channel": m["channel"], "id": m["id"], "thread_key": m["thread_key"]}, None

        def post(self, channel, text, thread_ts=None, **kw):
            """The bot's own post (Ask's first message): a new thread, no turn."""
            m = self.stub.add(channel, text, thread_key=thread_ts, event="message")
            return SimpleNamespace(channel=m["channel"], id=m["id"], thread_key=m["thread_key"])

    class _Deeper:
        """home_deeper as home_items calls it (state, start, step), with no
        model: home_deeper's own steps filter, labels and lines."""

        def __init__(self, stub):
            self.stub = stub

        def job(self, ref, item):
            s = self.stub
            if ref not in s.deepers:
                s.deepers[ref] = {"state": "unavailable", "note": D().NOTE_KEPT_NO_LOCAL} if (item or {}).get("kept") \
                    else {**s.deeper_result, "at": time.time() - 3600, **({"stale": True} if s.deeper_stale else {})} \
                    if s.deeper_stored else {"state": "none"}
            return s.deepers[ref]

        def state(self, fe, ref, item=None, *, row=None):
            """As home_deeper.stored_view: the moment's lines first ("Now",
            from home_deeper.now_lines, never stored, less the due day the
            item's head names), the stored text, the steps the item offers
            and Continue, who wrote it and when."""
            job, d = self.job(ref, item), D()
            if job.get("state") not in ("ready", "working") or not job.get("text"):
                return {k: v for k, v in job.items() if k != "steps"}
            lines = d.now_lines(row, now=time.time(), zone=self.stub.home_src("").zone, briefing={},
                                head_day=d._date((item or {}).get("why_day")))
            text = ("Now\n" + "\n".join(f"- {x}" for x in lines) + "\n\n" if lines else "") + job["text"]
            steps = [d._public_step(x) for x in d.offered(job.get("steps") or [], item)]
            return {**job, "text": text, "steps": steps + ([] if (item or {}).get("kept") else
                                                           [{"id": d.CONTINUE, "label": d.CONTINUE_LABEL}])}

        def start(self, fe, ref, item=None, *, row=None):
            s, job = self.stub, self.job(ref, item)
            s.deeper_posts.append(ref)
            if job["state"] in ("working", "unavailable") or (job["state"] == "ready" and not job.get("stale")):
                return {"ok": True, "state": job["state"], **({"note": job["note"]} if job.get("note") else {})}
            text = job.get("text") if job.get("stale") else None  # a stale one shows while the new one is written
            job.clear()
            job.update(state="working", **({"text": text, "stale": True} if text else {}))

            def done():
                job.clear()
                job.update(s.deeper_result, at=time.time())
                s.emit_item(ref)
            if s.deeper_delay is not None:
                threading.Timer(s.deeper_delay, done).start()
            return {"ok": True, "state": "working"}

        def step(self, fe, ref, step_id, item=None, *, row=None, arg=None):
            d, job = D(), self.job(ref, item)
            if step_id == d.CONTINUE:  # as home_deeper.open_conversation: Tacitus's first message, no turn
                ref_ = fe.post(MAIN, f"*{(item or {}).get('title')}*\n{job.get('text') or ''}\n\nFrom Home. "
                                     "Write here what to do next.")
                return {"ok": True, "said": "Opened a conversation with the briefing.",
                        "goto": f"#/{quote(MAIN, safe='')}/{quote(ref_.thread_key, safe='')}"}
            st = next((x for x in d.offered(job.get("steps") or [], item) if x["id"] == step_id), None)
            if st is None:
                return {"ok": False, "said": d.NOTE_STEP_GONE}
            return {"choice": st["choice"], "arg": st["params"].get("say") or st["params"].get("date") or None}

    @property
    def deeper_result(self) -> dict:
        """A ready briefing, as home_deeper keeps one; a test may set its own."""
        if self._deeper_result is None:
            day = (datetime.now(timezone.utc).date() + timedelta(days=5)).isoformat()
            steps = json.loads(json.dumps(DEEPER_STEPS))
            steps[1]["params"]["date"] = day
            return {"state": "ready", "text": D().render(DEEPER_SECTIONS), "steps": steps, "by": "local", "model": ""}
        return self._deeper_result

    @deeper_result.setter
    def deeper_result(self, value: dict) -> None:
        self._deeper_result = value

    def _real_home(self, src):
        """home_screen.Home over `src` on the stand-in front end, its hooks
        the stub's, home_deeper's part the stand-in's and the ledger's runs
        recorded, put back when the stub closes."""
        _bot_path()
        import home_items as I
        import home_screen as H
        import web_thread_state as wts
        self._deeper_result = None
        import case_briefing as CB
        import case_surface as CS
        import letter_surface as LS
        dd = D()
        self._put_back = [(I, "_deeper_mod", I._deeper_mod), (wts, "RUN", wts.RUN),
                          (LS, "load_cases", LS.load_cases), (CS, "load_cases", CS.load_cases),
                          (CS, "part_questions", CS.part_questions),
                          (CB, "_case_of", CB._case_of), (CB, "Store", CB.Store),
                          (CB, "LOCAL", CB.LOCAL), (CB, "_log", CB._log), (dd, "local_ready", dd.local_ready)]
        deeper = Stub._Deeper(self)
        I._deeper_mod = lambda: deeper
        LS.load_cases = lambda conn=None, open_only=True: list(self.letters)

        def cases_of(conn=None, *, open_only=True, kinds=None):
            pool = [dict(c, case_kind="letter") for c in self.letters] + \
                [dict(c, case_kind=c.get("kind")) for c in self.work]
            return [c for c in pool if not kinds or c["case_kind"] in kinds]
        CS.load_cases = cases_of
        CS.part_questions = lambda conn=None: [dict(q) for q in self.questions]
        CB._case_of = lambda case_id, case: None if case is None else {
            "case": CB.general(case), "rows": {}, "events": [], "version": "v1",
            "level": case.get("keep_level") or "full"}
        CB.Store = lambda path=None: Stub._CaseStore(self)
        CB.LOCAL = lambda prompt: {"ok": True, "text": json.dumps(self.case_answer or {}), "usage": {}, "reason": ""}
        CB._log = lambda rec: None
        dd.local_ready = lambda cfg=None: True
        wts.RUN = lambda script, *args: self.ledger_runs.append((script, *args)) or {"ok": True, "_exit": 0}
        self.clock_offset = 0.0  # the bot's clock against this one's, in seconds
        home = H.Home(Stub._FE(self), clock=lambda: time.time() + self.clock_offset, sources=self._noted(src),
                      background=False)
        home.hooks.draft, home.hooks.not_needed, home.hooks.outlook = self._draft, lambda rid, note: {"ok": True}, \
            (lambda conv: f"https://outlook.example.com/mail/{conv}")
        home.hooks.letter = lambda cid, answer, dest, words: self.letter_presses.append((cid, answer, dest, words)) or \
            {"ok": True, "said": "Tacitus is on it. Its card is on Home."}
        home.hooks.case = lambda cid, answer, part, words: self.case_presses.append((cid, answer, part, words)) or \
            {"ok": True, "said": "Tacitus is on it. Its card is on Home."}
        home.hooks.close = lambda lid, keep: self.home_presses.append(("close", lid, keep)) or {"ok": True}
        home.hooks.reopen = lambda lid: self.home_presses.append(("reopen", lid)) or {"ok": True}
        home.hooks.which = lambda qid, pick: self.home_presses.append(("which", qid, pick)) or \
            {"ok": True, "said": "Recorded. That one is marked done."}
        home.hooks.mail = lambda conv: self.mail_reads.append(conv) or list(self.mails.get(conv) or [])
        home.hooks.note = self._note
        home.hooks.tap = self._tap
        home.hooks.room = self._room
        return home

    def _noted(self, src):
        """The sources with the notes this stub holds (`notes`), as the bot's
        Hooks.notes gives them to Home; the new projects with their rooms
        (`roomed`) and the owner's Not now, as Home.new_projects reads them."""
        def got(tz=""):
            out = src(tz)
            if self.notes:
                out.notes = [dict(n) for n in self.notes]
            if out.projects:
                out.projects = [dict(p, room=bool(p.get("room")) or p.get("id") in self.roomed)
                                for p in out.projects]
                said = (self.home_meta.get("room-offers") or {}).get("not_now")
                out.room_not_now = dict(said) if isinstance(said, dict) else {}
            return out
        return got

    def _room(self, pid: str) -> dict:
        """Home's hooks.room: the project's room, opened once, as the bot's
        _open_project_channel opens it (a `channel` event)."""
        self.room_presses.append(pid)
        name = next((p.get("name") for p in self.home_src("").projects if p.get("id") == pid), pid)
        if pid in self.roomed:
            return {"ok": True, "said": f"{name} has a room already. It is in your list of rooms."}
        self.add_room(pid)
        self.roomed.add(pid)
        return {"ok": True, "said": f"Opened a room for {name}. It is in your list of rooms."}

    def _item_thread(self, info: dict) -> tuple[str, str]:
        """The item's one conversation, as the bot's _home_note keeps it: a
        new thread in the main channel that opens with Tacitus's line about
        the item, the first time."""
        key = str(info.get("key") or info.get("ref") or "")
        if key not in self.item_threads:
            root = self.add(MAIN, f"*{info.get('title') or 'An item'}*\n\nFrom Home (item {info.get('lid') or key}).",
                            event="message")
            self.item_threads[key] = (MAIN, root["thread_key"])
        return self.item_threads[key]

    def _note(self, info: dict, words: str, tap: str = "") -> dict:
        """Home's hooks.note: recorded, the owner's words posted in the item's
        one conversation, and the item's note is working (note_answer ends it)."""
        if not tap:
            self.note_presses.append((info, words))
        ch, tk = self._item_thread(info)
        self.add(ch, words, author="owner", thread_key=tk, event="message")
        self.notes = [n for n in self.notes if n.get("key") != info.get("key")]
        self.notes.insert(0, {"ref": info.get("ref"), "key": info.get("key"), "lid": info.get("lid"),
                              "conv": info.get("conv"), "case": info.get("case"), "state": "working",
                              "asked": words, "said": "", "at": time.time(), **({"tap": tap} if tap else {}),
                              "route": f"#/{quote(ch, safe='')}/{quote(tk, safe='')}"})
        return {"ok": True, "said": "Tacitus is working on it."}

    def _tap(self, info: dict, which: str) -> dict:
        """Home's hooks.tap: recorded, and the item's note is working, with
        the tap's fixed words as what was asked."""
        import home_items as I
        self.tap_presses.append((info, which))
        return self._note(info, I.TAPS[which], tap=which)

    def note_answer(self, ref: str, text: str, card: dict | None = None) -> dict | None:
        """The turn a note started ends: its answer in the item's thread, and
        with `card` a Send card under it (Where you answer: in the
        conversation); the note answered or drafted; a `home-item` event."""
        n = next((x for x in self.notes if x.get("ref") == ref), None)
        if n is None:
            return None
        ch, tk = self.item_threads[str(n.get("key") or ref)]
        self.add(ch, text, thread_key=tk, event="message")
        posted = self.add(ch, "", kind="card", thread_key=tk, card=card, event="card") if card else None
        n.update(state="drafted" if card else "answered", said=text,
                 **({"card": [ch, posted["id"]]} if posted else {}))
        self.set_home(self.real_payload())
        self.emit_item(ref)
        return posted

    class _CaseStore:
        """case_briefing's store for the stub: the one stored briefing
        (`case_stored`) at the case's version, and no looks."""

        def __init__(self, stub):
            self.stub = stub

        def get(self, cid):
            return json.loads(json.dumps(self.stub.case_stored)) if self.stub.case_stored else None

        def put(self, cid, rec):
            self.stub.case_stored = json.loads(json.dumps(rec))

        def look(self, cid, now):
            return None

        def since(self, cid):
            return None

    def real_payload(self) -> dict:
        """Home as the bot builds it now, less the choices that wait for an Undo."""
        import home_screen as H
        src = self._noted(self.home_src)("")
        src.hidden = self.real._hidden()
        return H.build(src)

    def _draft(self, rid: str, words: str, answer: str) -> dict:
        """The Replies card's draft turn, as the bot starts it: a line in
        Action requests that says the reply is being written."""
        said = (words or answer).strip().rstrip(".")
        m = self.add(DM, ":hourglass_flowing_sand: Drafting the reply" + (f": {said}." if said else "."),
                     kind="status", event="status")
        return {"ok": True, "channel": DM, "id": m["id"],
                "said": "Drafting the reply. Its Send card comes here when it is ready."}

    def home_act(self, body: dict):
        """POST /api/home/act: (the answer, a call to run once it is sent)."""
        self.acts.append(body)
        if body.get("choice") in self.act_answers:
            out, after = self.act_answers[body["choice"]], None
        else:
            out, after = self.real.act(body.get("ref", ""), body.get("choice", ""), body.get("arg", ""),
                                       body.get("version", ""))
        self.act_gate.wait(30)
        return out, after

    def emit_item(self, ref: str) -> None:
        """A `home-item` event: the item changed (its deeper briefing came)."""
        with self.cond:
            self.eseq += 1
            self.events.append((self.eseq, "home-item", {"ref": ref}))
            self.cond.notify_all()

    def emit_bot(self, channel: str = DM, text: str = "A new message from the stub.",
                 thread_key: str | None = None) -> dict:
        return self.add(channel, text, thread_key=thread_key, event="message")

    def find(self, channel: str, msg_id: str) -> dict | None:
        return next((m for m in self.messages if m["channel"] == channel and m["id"] == msg_id), None)

    def thread(self, channel: str, key: str) -> list[dict]:
        return [m for m in self.messages if m["channel"] == channel and m["thread_key"] == key]

    def view(self, m: dict) -> dict:
        rows = self.thread(m["channel"], m["thread_key"])
        out = dict(m)
        if rows and rows[0] is m:
            out["reply_count"] = len(rows) - 1
            out["last_at"] = rows[-1]["posted_at"]
        return out

    def parents(self, channel: str, limit: int, before: int | None) -> list[dict]:
        seen, out = set(), []
        for m in self.messages:
            if m["channel"] == channel and m["thread_key"] not in seen:
                seen.add(m["thread_key"])
                if before is None or m["seq"] < before:
                    out.append(self.row(m))
        out.sort(key=lambda p: p["seq"], reverse=True)
        return out[:limit]

    def row(self, m: dict) -> dict:
        """A thread row as the threads route gives it: the parent, its
        replies and its state."""
        st = self.states.get((m["channel"], m["thread_key"])) or {}
        name = self.names.get(m["thread_key"])
        rows = self.thread(m["channel"], m["thread_key"])
        last = rows[-1] if len(rows) > 1 else None
        cards = [dict(c) for c in self.live_cards(m["channel"]) if c["thread_key"] == m["thread_key"] and c is not m]
        return {**self.view(m), "state": st.get("state", "none"), "state_by": st.get("by", ""),
                "state_reason": st.get("reason", ""), "state_at": st.get("at", 0),
                "stale": bool(st.get("stale")), "tap": bool(st.get("tap")),
                "waiting": self.waiting(m["channel"]).get(m["thread_key"], 0),
                **({"cards": cards} if cards else {}),
                **({"last": {"author": last["author"], "kind": last["kind"], "at": last["posted_at"],
                             **({"outcome": outcome_of(last.get("text"))} if last["kind"] == "status" else {}),
                             "text": "" if last["deleted"] else (last["text"] or ((last.get("card") or {}).get("title"))
                                                                  or ((last.get("file") or {}).get("name")) or "")[:160]}}
                   if last else {}),
                **({"title": name} if name else {})}

    def everything(self, limit: int = 50, before: int | None = None) -> dict:
        """Everything's list, as the bot gives it (WebStore.everything): the
        threads of the EA channel and of each room that is not archived (nor
        hidden), and Scheduling's that wait on the owner (needs you off the stale shelf, or a
        card that waits), newest first message first, a page before
        `before`; `active` (the first page only) the ones that wait on the
        owner, then the ones begun before the last day with a reply in it,
        the newest move first in each."""
        with self.cond:
            rows, now = [], time.time()
            for cid, c in self.channels.items():
                if c["archived"] or c["kind"] not in ("main", "room", "sched") or cid == HEALTH:  # in any mode
                    continue
                for p in self.parents(cid, 10 ** 6, None):
                    if c["kind"] != "sched" or (p["state"] == "needs_you" and not p["stale"]) or p["waiting"]:
                        rows.append((p, c["kind"]))
            page = sorted([p for p, _k in rows if before is None or p["seq"] < before], key=lambda p: -p["seq"])[:limit]
            outcome_of("")  # puts botcore on the path
            from botcore.chat import activity as act  # the bot's own rule, one meaning of active
            moved = []
            for p, k in rows:
                last = p.get("last") or {}
                how = act.kind(live_card=bool(p["waiting"]), state=p["state"], stale=p["stale"], replies=p["reply_count"],
                               last_author=last.get("author"), last_kind=last.get("kind"), last_outcome=last.get("outcome"),
                               moved_at=p["last_at"], began_at=p["posted_at"], now=now)
                if how == act.WAITS or (how == act.MOTION and k != "sched"):
                    moved.append((how != act.WAITS, -p["last_at"], p))
            moved.sort(key=lambda x: x[:2])
            return {"threads": page, "active": [p for *_k, p in moved[:30]] if before is None else [], "as_of": self.eseq}

    def recent(self, limit: int = 20) -> dict:
        """The drawer's Recent list in one snapshot, as the bot gives it."""
        with self.cond:
            self.recent_gets += 1
            rows = []
            for cid, c in self.channels.items():
                counts = self.counts(cid)["unread_threads"]
                for p in [] if c["archived"] or c.get("muted") or cid == HEALTH else self.parents(cid, 10 ** 6, None):
                    if self.conversation(c, p):
                        rows.append({**p, "channel_name": c["name"],
                                     "unread": counts.get(p["thread_key"], 0)})
            rows.sort(key=lambda r: -r["last_at"])
            return {"threads": rows[:limit], "as_of": self.eseq}

    def conversation(self, c: dict, p: dict) -> bool:
        """The bot's rule for Recent (web_frontend.is_conversation)."""
        if p["kind"] in ("card", "status") or c["kind"] == "digest":
            return False
        if c["kind"] == "dm":
            return p["author"] == "owner"
        if any(m["author"] == "owner" for m in self.thread(p["channel"], p["thread_key"])):
            return True
        return c["kind"] == "main" and p["author"] == "bot" and bool(BRIEFING.match(p["text"] or ""))

    def requests(self, limit: int = 40) -> dict:
        """Action requests as blocks, as the bot gives them (WebFrontend.
        requests): each card and status line of the DM and each thread
        there that opens with a plain message, with the bot's own words for
        the folded block (botcore's action_requests) and its urgency from
        `request_context` ({message id: {"project", "due", "starts"}}), the
        made-up deadlines a test sets."""
        import sys
        sys.path.insert(0, str(WEBUI.parents[2]))
        from botcore.chat import action_requests as ar
        with self.cond:
            self.requests_gets += 1
            firsts = {}
            for m in self.messages:
                if m["channel"] == DM:
                    firsts.setdefault(m["thread_key"], m["id"])
            waiting, done = [], []
            for m in sorted(self.messages, key=lambda m: -m["seq"]):
                if m["channel"] != DM or m["deleted"] or (m["kind"] not in ("card", "status")
                                                          and firsts[m["thread_key"]] != m["id"]):
                    continue
                if self.one_list and not ar.listed(m, self.tags.get(m["id"], "")):
                    continue  # a Home item, or a reply turn's own thread
                c = m.get("card") or {}
                live = m["kind"] == "card" and bool(c.get("actions") or c.get("select")) and not c.get("undo")
                ctx = self.request_context.get(m["id"], {})
                busy = ar.working(m, time.time())
                j = {**self.view(m), "waiting": live, "working": busy, **ar.block(m),
                     **ar.urgency(m, live, ctx), "project": ctx.get("project", ""),
                     **({"briefing": ctx["briefing"]} if ctx.get("briefing") else {})}
                nxt = ar.next_request(m, DM)
                if nxt and self.find(DM, nxt):
                    j["next"] = nxt
                j["lines"] = ar.lines_of(m, self.thread(DM, m["thread_key"]), self.tags)
                (waiting if live or busy else done).append(j)
            for j in self.elsewhere():
                ctx = self.request_context.get(j["id"], {})
                j.update({**ar.block(j), **ar.urgency(j, j["waiting"], ctx), "project": ctx.get("project", "")})
                (waiting if j["waiting"] or j["working"] else done).append(j)
            done.sort(key=lambda j: -j["posted_at"])
            return {"waiting": ar.order(waiting), "done": done[:limit], "as_of": self.eseq}

    def elsewhere(self) -> list[dict]:
        """The gated cards that live in a conversation and not in the DM, and
        their status lines, newest first, as the bot lists them in Action
        requests (WebStore._elsewhere): `elsewhere` and `place`, the
        conversation the block links to."""
        import sys
        sys.path.insert(0, str(WEBUI.parents[2]))
        from botcore.chat import action_requests as ar
        out = []
        with self.cond:
            for m in sorted(self.messages, key=lambda m: -m["seq"]):
                c = m.get("card") or {}
                ch = self.channels.get(m["channel"]) or {}
                if m["channel"] == DM or m["deleted"] or m["kind"] not in ("card", "status") \
                        or c.get("kind") not in ar.GATED or ch.get("archived") or m["seq"] <= self.seeded:
                    continue
                live = m["kind"] == "card" and bool(c.get("actions") or c.get("select")) and not c.get("undo")
                out.append({**self.view(m), "waiting": live, "working": ar.working(m, time.time()),
                            "elsewhere": True, "lines": [],
                            "place": {"channel": m["channel"], "thread_key": m["thread_key"],
                                      "kind": ch.get("kind", ""), "name": ch.get("name", "")}})
        return out

    def set_state(self, channel: str, thread_key: str, state: str, by: str = "rule",
                  reason: str = "", *, at: float | None = None, stale: bool = False,
                  tap: bool = False) -> dict:
        """Set a thread's state and send the `thread_state` event; `tap` marks
        a state that only says a card waits (thread_state.waits_on_tap)."""
        with self.cond:
            st = {"state": state, "by": by, "reason": reason, "at": at or time.time(),
                  "stale": stale, "tap": tap}
            self.states[(channel, thread_key)] = st
            self.eseq += 1
            self.events.append((self.eseq, "thread_state",
                                {"channel": channel, "thread_key": thread_key, **st}))
            self.cond.notify_all()
            return st

    def add_stale(self, items=None) -> list[dict]:
        """Threads on the stale shelf, quietly (as history): [(channel, text,
        state, days)], `days` since the thread's last message; the model set
        each state two days after it, as the bot ages a shelf from the last
        message. Answers the first messages."""
        items = items or [(MAIN, "Reply to the visiting speaker about parking", "needs_you", 9),
                          (ROOM, "Check the draft budget table", "needs_you", 12),
                          (SCHED, "Find a time with the review panel", "waiting", 16)]
        out = []
        for channel, text, state, days in items:
            at = time.time() - days * 86400
            m = self.add(channel, text, author="owner", at=at - 60, history=True)
            self.add(channel, "Done. One question is left for you.", thread_key=m["thread_key"], at=at,
                     history=True)
            self.states[(channel, m["thread_key"])] = {
                "state": state, "by": "model", "reason": "A question waits for you.", "at": at + 2 * 86400,
                "stale": True}
            out.append(m)
        return out

    def needs(self) -> list[dict]:
        """Every thread that waits on the owner (needs_you off the stale
        shelf), newest first, each with its channel's name."""
        out = [{**p, "channel_name": self.channels[c]["name"]} for c in self.channels
               for p in self.parents(c, 10 ** 6, None) if p["state"] == "needs_you" and not p["stale"]
               and not p["tap"] and p["kind"] not in ("card", "status")
               and (self.channels[c]["kind"] != "dm" or p["author"] == "owner")]
        out.sort(key=lambda p: (p["state"] != "needs_you", -p.get("last_at", p["posted_at"])))
        return out[:200]

    def add_room(self, project: str, status: str = "active", domain: str = "") -> dict:
        """A new room for `project` (its store `status` and `domain`, as the
        bot's room_projects gives them), sent as a `channel` event."""
        with self.cond:
            slug = re.sub(r"[^a-z0-9]+", "-", project.lower()).strip("-")
            row = {"id": f"r{len(self.channels) + 1}", "name": f"ea-{slug}", "kind": "room",
                   "archived": False, "color": ROOM_COLORS[0],
                   "project": {"id": slug, "name": project, "status": status, "domain": domain}}
            self.channels[row["id"]] = row
            self.eseq += 1
            self.events.append((self.eseq, "channel", self.channel_event(row["id"])))
            self.cond.notify_all()
            return row

    def change_room(self, cid: str, **fields) -> tuple[int, dict]:
        """Rename, archive, bring back, mute or unmute a room as the bot
        does: (status, the row or the error), and a `channel` event for a
        change."""
        with self.cond:
            row = self.channels.get(cid)
            if row is None:
                return 404, {"error": "no such room"}
            if set(fields) == {"muted"}:
                if row["kind"] in ("main", "dm"):
                    return 400, {"error": "Ask Tacitus and Direct messages cannot be muted."}
            elif set(fields) == {"pinned"}:
                if row["kind"] != "room":
                    return 400, {"error": "Only a project can be pinned."}
                if not isinstance(fields["pinned"], bool):
                    return 400, {"error": "pinned is true or false."}
            elif set(fields) == {"color"}:
                if row["kind"] != "room":
                    return 400, {"error": "Only a room has a color."}
                if fields["color"] not in ROOM_COLORS:
                    return 400, {"error": "Pick one of the colors in the room's menu."}
            elif row["kind"] != "room":
                return 400, {"error": "Only a room can be renamed or archived."}
            name = fields.get("name")
            if name is not None and any(c is not row and c["name"].lower() == name.lower()
                                        for c in self.channels.values()):
                return 409, {"error": "Another room has that name."}
            self.room_changes.append({"id": cid, **fields})
            if any(row.get(k) != v for k, v in fields.items()):
                row.update(fields)
                if name is not None and row.get("project"):
                    # the project follows its room's name (project_rename, a name typed with spaces)
                    row["project"] = {**row["project"], "name": name.removeprefix("ea-")}
                self.eseq += 1
                self.events.append((self.eseq, "channel", self.channel_event(cid)))
                self.cond.notify_all()
            return 200, self.channel_event(cid)

    def freeze_streams(self) -> None:
        """The open streams go silent and stay open, as on a connection that
        died without a word (a laptop that slept, a changed network); a new
        stream works."""
        with self.cond:
            self.frozen = self.generation
            self.generation += 1
            self.cond.notify_all()

    def drop_streams(self, refuse: int = 0) -> None:
        """Close every open event stream; the next `refuse` stream
        requests get a 503, as a server restarting would answer."""
        with self.cond:
            self.generation += 1
            self.refuse_streams = refuse
            self.cond.notify_all()

    def held(self, method: str, api_path: str) -> float:
        """How long the answer to this request waits (`slow`)."""
        with self.cond:
            for key, wait in self.slow.items():
                if f"{method} {api_path}".startswith(key):
                    return (wait.pop(0) if wait else 0) if isinstance(wait, list) else wait
        return 0

    def lag(self) -> None:
        """In the stress mode, a random wait of 0 to its milliseconds."""
        if self.stress:
            time.sleep(self.rng.uniform(0, self.stress["ms"]) / 1000)

    def close(self) -> None:
        """Takes no more requests, waits (5 s at most) for the ones it is
        answering, then puts back what it patched: a request still on its
        way from the test before must not reach the next test's patches."""
        with self.cond:
            self.closed = True
            self.cond.notify_all()
            self.cond.wait_for(lambda: self.answering == 0, timeout=5)
        for mod, name, was in getattr(self, "_put_back", []):
            setattr(mod, name, was)

    def enter(self) -> bool:
        """A request starts being answered; False once the stub is closed."""
        with self.cond:
            if self.closed:
                return False
            self.answering += 1
            return True

    def leave(self) -> None:
        with self.cond:
            self.answering -= 1
            self.cond.notify_all()

    def _ticker(self, every: float) -> None:
        n = 0
        while not self.closed:
            time.sleep(every)
            n += 1
            self.emit_bot(MAIN, f"Tick {n} from the stub.", WEEKLY)

    def _seed(self) -> None:
        t0 = time.time() - 3 * 86400
        ask = self.add(MAIN, "Draft a reply to the budget question from the example lab.",
                       author="owner", reactions=["eyes", "white_check_mark"], at=t0)
        tk = ask["thread_key"]
        self.add(MAIN, "Draft created. **To:** someone@example.org\n\n- Point one\n- Point *two*\n\n"
                 "The row is `ledger 12`. See [the guide](https://example.org/guide) :memo:",
                 thread_key=tk, at=t0 + 60)
        self.add(MAIN, "", kind="card", thread_key=tk, at=t0 + 61, card={
            "kind": "send", "title": ":lock: *Confirm send*",
            "fields": [{"label": "To", "value": "someone@example.org"},
                       {"label": "Subject", "value": "Re: \ue000Budget\ue001 question \u202eevil"}],
            "lines": ["Reply-all to the thread. <https://example.org/thread|Open the thread>"],
            "body": "Hi there,\n\nThe budget covers both trips.\n\n<b>not bold</b>\n\nThanks",
            "quoted": "On Monday someone wrote:\n> Does the budget cover the trips?",
            "actions": [
                {"id": "send", "label": "Send", "value": {"draft": "d1"}, "style": "primary", "word": "send"},
                {"id": "edit", "label": ":pencil2: Edit", "value": {"draft": "d1"}, "style": "", "word": "edit"},
                {"id": "cancel", "label": "Cancel", "value": {"draft": "d1"}, "style": "danger", "word": "cancel"}],
            "select": None, "block_id": "", "footer": "Code ABCD", "fallback_text": "Confirm send",
            "thread_ts": tk, "ea_channel": MAIN, "content_fingerprint": "", "no_default": False})
        odd = self.add(MAIN, "Markup check: <img src=x onerror=\"window.__xss=1\"> "
                       "<script>window.__xss=2</script> [click](javascript:window.__xss=3)\n\n"
                       "| Item | Cost |\n|---|---|\n| Trip | 100 |\n\n```\nprint('<b>')\n```",
                       at=t0 + 3600)
        self.add(MAIN, ":white_check_mark: Sent to someone@example.org.", kind="status",
                 thread_key=odd["thread_key"], at=t0 + 3700)
        # Action requests holds one request, answered; a test adds the ones that wait.
        self.add(DM, ":white_check_mark: Sent to someone@example.org.", kind="status", at=t0 + 7000, card={
            "kind": "send", "title": ":lock: *Confirm send*",
            "fields": [{"label": "To", "value": "someone@example.org"}, {"label": "Subject", "value": "Re: Room booking"}],
            "lines": [], "body": "The room is booked.", "quoted": "",
            "actions": [{"id": "send", "label": "Send", "value": {"draft": "d0"}, "style": "primary", "word": "send"}],
            "select": None, "block_id": "", "footer": "", "fallback_text": "Confirm send", "thread_ts": "",
            "ea_channel": MAIN, "content_fingerprint": "", "no_default": False})
        self.add(MAIN, "", kind="card", at=t0 + 7200, card={
            "kind": "room", "title": ":lock: *Open a room*", "fields": [],
            "lines": ["Pick a project for this thread."], "body": "", "quoted": "",
            "actions": [{"id": "create", "label": "Create", "value": "c", "style": "primary", "word": "create"},
                        {"id": "skip", "label": "Skip", "value": "s", "style": "", "word": "skip"}],
            "select": {"id": "pick_project", "placeholder": "Choose a project",
                       "options": [["Example project", "p1"], ["Another project", "p2"]]},
            "block_id": "", "footer": "", "fallback_text": "Open a room", "thread_ts": "",
            "ea_channel": DM, "content_fingerprint": "", "no_default": False})
        png = (WEBUI / "icon-192.png").read_bytes()
        self.files["f1"] = ("figure.png", "image/png", png)
        self.files["f2"] = ("notes.pdf", "application/pdf", b"%PDF-1.4 made-up\n")
        fig = self.add(MAIN, "Here is the figure.", author="owner", kind="file", at=t0 + 9000,
                       file=self.file_ref("f1"))
        self.add(MAIN, "", kind="file", thread_key=fig["thread_key"], at=t0 + 9100,
                 file={"id": "f2", "name": "notes.pdf", "url": "", "mimetype": "application/pdf",
                       "size": 17})
        self.add(MAIN, ":calendar: Weekly plan\n\n# Monday\nTwo meetings.", thread_key=WEEKLY, at=t0 + 100)
        self.add(MAIN, "Tuesday is open.", thread_key=WEEKLY, at=t0 + 200)
        self.add(MAIN, "Wednesday has a review.", thread_key=WEEKLY, at=t0 + 300)
        sched = self.add(SCHED, ":hourglass_flowing_sand: Finding a time for the review.", at=t0 + 400)
        room = self.add(ROOM, "Project notes live here.", at=t0 + 500)
        self.add(OLD, "This room is archived.", at=t0 - 86400)
        # Every channel starts read, but the weekly plan's two replies in the main one.
        for cid in self.channels:
            self.floors[cid] = max((m["seq"] for m in self.messages if m["channel"] == cid), default=0)
        self.floors[MAIN] = self.thread(MAIN, WEEKLY)[0]["seq"]
        for m, state, reason in (
                (ask, "needs_you", "The card still has its Send button."),
                (odd, "done", "The card was acted on and nothing asks anything since."),
                (fig, "working", "You wrote last and the bot has not answered yet."),
                (sched, "waiting", "The other side has not picked a time yet."),
                (room, "needs_you", "The bot asked which project this is for.")):
            self.states[(m["channel"], m["thread_key"])] = {"state": state, "by": "rule", "reason": reason,
                                                            "at": m["posted_at"]}

    # inbound from the app

    def post(self, channel: str, text: str, thread_key: str | None, file: dict | None = None,
             nonce: str | None = None) -> dict:
        if self.channels.get(channel, {}).get("kind") == "dm":
            # The DM takes taps only: the words start a conversation in the main channel.
            first = self.thread(channel, thread_key)[:1] if thread_key else []
            title = ((first[0].get("card") or {}).get("title") or first[0]["text"]).strip(":lock* ") if first else ""
            line = (f"You wrote this about a card on Home: [{title}](#/{channel}/{thread_key})."
                    if title else "You wrote this on a card, which takes taps only, so it starts here.")
            channel, thread_key = MAIN, self.add(MAIN, line, event="message")["thread_key"]
        m = self.add(channel, text, author="owner", kind="file" if file else "message",
                     thread_key=thread_key, file=file, event="file" if file else "message")
        self.posts.append({"channel": channel, "text": text, "thread_key": thread_key, "file": file})
        room = next((self.channels.get(r) for w, r in self.hints.items() if channel == MAIN and not thread_key
                     and w in text.lower()), None)
        self.post_nonces.append(nonce)
        if self.echo:
            def later():
                self.change(m, "reaction", reactions=["eyes"])
                ask = ROOM_ASK.match(text)
                reply = f"Stub reply to: {text[:40] or 'a file'}"
                if ask:
                    reply = f":file_folder: Opened #{self.add_room(ask['name'])['name']} for *{ask['name']}*."
                self.add(channel, reply, thread_key=m["thread_key"], event="message")
                self.change(m, "reaction", reactions=["white_check_mark"])
            threading.Timer(0.3, later).start()
        if room and not room.get("archived"):
            return {**self.view(m), "suggest": {"channel": room["id"], "project": (room.get("project") or {}).get("id", ""),
                                                "name": (room.get("project") or {}).get("name", room["name"])}}
        return self.view(m)

    def file_ref(self, fid: str) -> dict:
        """The record of a file the stub holds, with a picture's size read as the bot reads it."""
        if str(WEBUI.parents[2]) not in sys.path:
            sys.path.insert(0, str(WEBUI.parents[2]))
        from botcore.chat.picture_size import picture_size
        name, mime, data = self.files[fid]
        shown = picture_size(data) if mime.startswith("image/") else None
        return {"id": fid, "name": name, "url": "", "mimetype": mime, "size": len(data),
                **(dict(zip(("width", "height"), shown)) if shown else {})}

    def intake(self, files: list[tuple[str, bytes]], text: str, nonce: str | None = None) -> dict:
        """POST /api/intake as the bot answers it: the files start a new
        conversation in the EA channel (the first carries the text), and
        the bot files each one there with one receipt (file_drop.py): a
        name with `ask` in it gets the question card (two projects and No
        project), a `.bin` file the plain line that it could not be read,
        any other the note that it was filed, with Wrong project."""
        self.intakes.append({"text": text, "nonce": nonce, "files": list(files)})
        refs = []
        for fname, data in files:
            fid = f"f{len(self.files) + 1}"
            mime = "image/png" if data.startswith(b"\x89PNG") else "application/octet-stream"
            self.files[fid] = (fname or "upload", mime, data)
            refs.append(self.file_ref(fid))
        first = self.add(MAIN, text, author="owner", kind="file", file=refs[0], event="file")
        self.post_nonces.append(nonce)
        for ref in refs[1:]:
            self.add(MAIN, "", author="owner", kind="file", thread_key=first["thread_key"], file=ref, event="file")
        tk = first["thread_key"]

        def receipts():
            self.change(first, "reaction", reactions=["eyes"])
            for n, ref in enumerate(refs, 1):
                name = ref["name"] or "upload"
                if name.endswith(".bin"):
                    self.add(MAIN, f":warning: I could not read *{name}*: I cannot read a .bin file. "
                             "It is saved; nothing was filed.", thread_key=tk, event="message")
                    continue
                base = {"fields": [], "body": "", "quoted": "", "select": None, "footer": "",
                        "thread_ts": tk, "ea_channel": MAIN, "content_fingerprint": "", "no_default": False}
                if "ask" in name:
                    card = {**base, "kind": "file_ask", "title": ":file_folder: Which project is this file for?",
                            "lines": [f"*{name}*: A document, 120 words."],
                            "actions": [{"id": "filedrop_pick", "label": p, "value": {"f": n, "p": pid},
                                         "style": "", "word": "pick"}
                                        for p, pid in (("Harbor survey", "harbor-survey"), ("Lab move", "lab-move"))]
                            + [{"id": "filedrop_pick", "label": "No project", "value": {"f": n, "p": ""},
                                "style": "", "word": "none"}],
                            "select": {"id": "filedrop_pick_menu", "placeholder": "Another project…",
                                       "options": [["Harbor survey", "harbor-survey"], ["Lab move", "lab-move"]]},
                            "block_id": f"filedrop-pick::{n}", "fallback_text": f"Which project is {name} for?"}
                else:
                    card = {**base, "kind": "file_filed", "undo": True,
                            "title": f":file_folder: Filed *{name}* under *Harbor survey*.",
                            "lines": ["A document, 120 words. Matched by its people."],
                            "actions": [{"id": "filedrop_wrong", "label": "Wrong project",
                                         "value": {"f": n}, "style": "", "word": "wrong"}],
                            "block_id": "", "fallback_text": f"Filed {name} under Harbor survey."}
                self.add(MAIN, card["fallback_text"], kind="card", thread_key=tk, card=card, event="card")
            self.change(first, "reaction", reactions=["white_check_mark"])
        if self.echo:
            threading.Timer(0.3, receipts).start()
        return self.view(first)

    def search(self, q: str, limit: int = 50, channel: str | None = None) -> list[dict]:
        """Every message that holds each word of `q`, newest first; with
        `channel`, only that place's messages, as the server's `channel`
        parameter does."""
        words = q.lower().split()
        self.owner_actions.append({"verb": "search", "q": q, "channel": channel})
        out = []
        for m in sorted(self.messages, key=lambda m: -m["posted_at"]):
            text = m["text"] or ""
            if m["deleted"] or not words or not all(w in text.lower() for w in words):
                continue
            if channel and m["channel"] != channel:
                continue
            first = self.thread(m["channel"], m["thread_key"])[0]
            at = max(0, text.lower().find(words[0]) - 50)
            out.append({"channel": m["channel"], "channel_name": self.channels[m["channel"]]["name"],
                        "thread_key": m["thread_key"], "id": m["id"], "author": m["author"],
                        "kind": m["kind"], "posted_at": m["posted_at"],
                        "thread_title": ((first.get("card") or {}).get("title") or first["text"]).split("\n")[0][:120],
                        "snippet": " ".join(text[at:at + 160].split())})
        return out[:limit]

    def find_or_ask(self, q: str, limit: int = 5) -> dict:
        """GET /api/find as the bot answers it (WebFrontend.find), ranked by
        the bot's own rule: the to-dos and people in `finds` (by default
        the items of Home's lists, each open and on Home, and FIND_EXTRA),
        the conversations by their first message, and search()'s hits."""
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "botcore"))
        from botcore.chat import find as rule
        self.owner_actions.append({"verb": "find", "q": q, "limit": limit})
        things = self.finds
        if things is None:
            home = self.home or {}
            things = [{"kind": "item", "ref": it.get("ref") or it.get("id"), "title": it.get("title", ""),
                       "detail": it.get("detail", ""), "state": "open", "on_home": True, "rank": 2}
                      for k in ("left", "held") for it in home.get(k) or []] + FIND_EXTRA
        firsts: dict = {}
        for m in sorted(self.messages, key=lambda m: m["posted_at"]):
            firsts.setdefault((m["channel"], m["thread_key"]), m)
        talks = [{"kind": "conversation", "channel": ch, "channel_name": self.channels[ch]["name"], "thread_key": tk,
                  "title": ((m.get("card") or {}).get("title") or m["text"] or "").split("\n")[0][:120],
                  "at": max(x["posted_at"] for x in self.thread(ch, tk))}
                 for (ch, tk), m in firsts.items() if not m["deleted"] and self.channels[ch]["kind"] != "digest"
                 and ch != HEALTH]  # the health room's stay out in any mode

        def answer(terms: list, states: list) -> dict:
            hits = [] if states or not terms else [x for x in self.search(" ".join(terms), 200) if x.get("channel") != HEALTH]
            return {"states": states,
                    "items": rule.rank(terms, states, [r for r in things if r["kind"] == "item"], limit),
                    "people": rule.rank(terms, [], [] if states else [r for r in things if r["kind"] == "person"], limit),
                    "conversations": rule.rank(terms, [], [] if states else [t for t in talks if t["title"]], limit),
                    "messages": {"rows": hits[:limit], "n": len(hits)}}
        terms, states = rule.parse(q)
        out = answer(terms, states)
        return out if not states or out["items"]["n"] else answer(rule.words(q), [])

    def own(self, verb: str, channel: str, msg_id: str, body: dict) -> tuple[int, dict]:
        """A reaction, an edit or a removal, checked as the bot checks it."""
        m = self.find(channel, msg_id)
        self.owner_actions.append({"verb": verb, "channel": channel, "id": msg_id, **body})
        if m is None:
            return 404, {"error": "no such message"}
        if verb == "react":
            have = m["owner_reactions"]
            self.change(m, "reaction", owner_reactions=[r for r in have if r != body.get("emoji")]
                        if body.get("emoji") in have else [*have, body.get("emoji")], updated_at=m["updated_at"])
            return 200, self.view(m)
        if m["author"] != "owner" or m["kind"] != "message":
            return 403, {"error": "You can change only your own messages."}
        if time.time() - m["posted_at"] > 15 * 60:
            return 409, {"error": "You can change a message only in its first 15 minutes."}
        if verb == "edit":
            self.change(m, "update", text=body["text"])
        else:
            self.change(m, "update", text="", deleted=True, owner_reactions=[])
        return 200, self.view(m)

    def reply_answered(self, m: dict, body: dict) -> None:
        """The bot's web path for a Replies row answered (`reply_flow`): the
        card says the reply is being written; `reply_delay` seconds later,
        and once `reply_hold` is set (a test that looks at the writing state
        clears it first, so a slow page cannot miss that state), the draft's
        Send request is posted and the row's card links to it."""
        said = (body.get("text") or (body.get("value") or {}).get("choice") or "").strip().rstrip(".")
        self.change(m, "status", kind="status",
                    text=":hourglass_flowing_sand: Drafting the reply" + (f": {said}." if said else "."))

        def drafted():
            self.reply_hold.wait(10)
            q = (m.get("card") or {}).get("question") or {}
            card = self.add(DM, "", kind="card", event="card", card={
                "kind": "send", "title": ":lock: *Send this reply?*",
                "fields": [{"label": "To", "value": "pat@example.org"},
                           {"label": "Subject", "value": f"Re: {q.get('about') or 'Your note'}"}],
                "lines": [], "body": f"Hi Pat,\n\n{said or 'Thanks for the note.'}\n\nThanks", "quoted": "",
                "actions": [{"id": "approve_send", "label": ":outbox_tray: Send", "value": {"d": 2}, "style": "primary",
                             "word": "send"},
                            {"id": "cancel_send", "label": "Cancel", "value": {"d": 2}, "style": "danger", "word": "cancel"}],
                "select": None, "block_id": "", "footer": "", "fallback_text": "Send this reply?", "thread_ts": "",
                "ea_channel": DM, "content_fingerprint": "", "no_default": False})
            self.change(m, "status", kind="status", text=":white_check_mark: Draft ready. Its Send card: "
                        f"[open it](/chat/#/{DM.replace(':', '%3A')}/{card['thread_key']}/{card['id']})")
        threading.Timer(self.reply_delay, drafted).start()

    def refusal(self, m: dict, body: dict) -> str:
        """The bot's words for a press it refuses before the card's handler
        runs, else "": a date action takes an ISO day within its `min` and
        `max` as its line, checked by the bot's own web_frontend._picked_day."""
        import sys
        sys.path.insert(0, str(WEBUI.parents[2]))
        from botcore.chat import web_frontend as wf
        aid = str(body.get("action_id") or "")
        act = next((a for a in (m.get("card") or {}).get("actions") or [] if a.get("id") == aid), {})
        try:
            if act.get("date"):
                wf._picked_day(str(body.get("text") or ""), act["date"])
        except wf._HttpError as e:
            return e.message
        return self.click_refusals.get(aid, "")

    def click(self, channel: str, msg_id: str, body: dict) -> bool | str:
        """True for a press the stub takes, the bot's words for one it refuses, False for no such card."""
        m = self.find(channel, msg_id)
        if not m or m["kind"] != "card":
            return False
        said = self.refusal(m, body)
        if said:
            self.refused_clicks.append((body.get("action_id"), body, said))
            return said
        self.clicks.append({"channel": channel, "id": msg_id, **body})
        if self.reply_flow and (m.get("card") or {}).get("kind") == "replies" and (
                body.get("action_id", "").startswith("reply_choice_")
                or body.get("action_id") == "reply_draft" and body.get("text")):
            threading.Timer(0.2, lambda: self.reply_answered(m, body)).start()
            return True
        label = body.get("selected") or body.get("action_id")
        threading.Timer(0.2, lambda: self.change(
            m, "status", kind="status", text=f":white_check_mark: Done: {label}.")).start()
        return True


class Handler(BaseHTTPRequestHandler):
    stub: Stub

    def log_message(self, *args) -> None:
        pass

    def parse_request(self) -> bool:
        ok = super().parse_request()
        self.stub.lag()  # the request on its way, in the stress mode
        self.entered = ok and self.stub.enter()
        if ok and not self.entered:  # the stub is closed: no answer
            self.close_connection = True
        return self.entered

    def handle_one_request(self) -> None:
        self.entered = False
        try:
            super().handle_one_request()
        finally:
            if self.entered:
                self.stub.leave()

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.stub.lag()  # and the answer on its way back
        time.sleep(self.stub.held(self.command, urlsplit(self.path).path.removeprefix(BASE + "/api")))
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if "json" in ctype else "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data, extra: dict | None = None) -> None:
        self._send(code, json.dumps(data).encode(), "application/json", extra)

    def _owner(self) -> bool:
        if not self.stub.pair_token:
            return True
        jar = SimpleCookie(self.headers.get("Cookie") or "")
        return "ea_web" in jar and jar["ea_web"].value == self.stub.pair_token

    def _body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _parts(self) -> list[tuple[str, str | None, bytes]]:
        ctype = self.headers.get("Content-Type") or ""
        msg = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + self._body())
        return [(p.get_param("name", header="content-disposition") or "", p.get_filename(),
                 p.get_payload(decode=True) or b"") for p in msg.iter_parts()]

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        path = url.path
        if path == BASE:
            self.send_response(301)
            self.send_header("Location", BASE + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not path.startswith(BASE + "/"):
            return self._json(404, {"error": "not found"})
        rest = path[len(BASE) + 1:]
        if rest == "manifest.sig.json":
            if self.stub.bundle is None:
                return self._json(404, {"error": "not found"})
            return self._send(200, self.stub.bundle.body, "application/json")
        if not rest.startswith("api/"):
            return self._static(rest or "index.html")
        if not self._owner():
            return self._json(401, {"error": "not the owner"})
        parts = [unquote(p) for p in rest.split("/")[1:]]
        q = parse_qs(url.query)
        s = self.stub
        if len(parts) == 2 and parts[0] == "modals":
            return self._json(200, {"modal": s.modal_views.get(parts[1].removeprefix("web:"))})
        if parts == ["me"]:
            return self._json(200, {"owner": "owner", "bot": "bot", "public_url": s.public_url,
                                    "bundle": s.bundle.hash if s.bundle else "",
                                    "settings": s.settings, "push": s.push, "light": s.status is not None,
                                    "home": s.home is not None, "one_list": s.one_list,
                                    **({"brand": s.brand} if s.brand is not None else {}),
                                    **({"rooms": s.rooms} if s.rooms is not None else {}),
                                    **({"claude": s.claude} if s.claude is not None else {}),
                                    **({"relay": True} if s.relay_pairing else {}),
                                    **({"owner_routes": "none" if s.code_paired else "all",
                                        "pair_codes": not s.code_paired, "code_paired": s.code_paired}
                                       if s.paired is not None else {}),
                                    "apps": s.app_addresses,
                                    **({"passkeys": s.passkey_addresses} if s.passkey_addresses else {}),
                                    **({"owner_routes": s.owner_routes, "handoff": s.handoff} if s.owner_routes else {})})
        if len(parts) == 2 and parts[0] == "settings" and parts[1] in s.pages:
            got = s.pages[parts[1]]
            return self._json(got[0], {"error": got[1]}) if isinstance(got, tuple) else self._json(200, got)
        if parts == ["settings", "routing"] and "routing" in s.settings:
            return self._json(200, {**s.routing, "simple": simple(s.routing, s.ready)})
        if parts == ["settings", "notify"] and "notify" in s.settings:
            return self._json(200, s.notify)
        if parts == ["settings", "debug"] and "debug" in s.settings:
            return self._json(200, {"on": s.debug})
        if parts == ["settings", "details"] and "details" in s.settings:
            return self._json(200, {"on": s.details})
        if parts == ["settings", "quick"] and "quick" in s.settings:
            return self._json(200, {"on": s.quick})
        if parts == ["settings", "home"] and "home" in s.settings:
            return self._json(200, s.home_settings)
        if parts == ["settings", "week"] and "week" in s.settings:
            return self._json(200, s.week)
        if parts == ["settings", "sky"] and s.sky is not None:
            return self._json(200, s.sky)
        if parts == ["settings", "transcripts"] and s.transcripts is not None:
            return self._json(200, {**s.transcripts, "max": 10})
        if parts == ["settings", "closed"] and s.unasked is not None:
            return self._json(200, s.unasked_page())
        if parts == ["settings", "tidy"] and s.tidy is not None:
            return self._json(200, s.tidy)
        if parts == ["settings", "passkey"] and "passkey" in s.settings:
            return self._json(200, s.passkey)
        if parts == ["home"] and s.home is not None:
            s.home_gets.append({"tz": q.get("tz", [""])[0], "dev": q.get("dev", [""])[0]})
            return self._json(200, s.home)
        if parts == ["home", "item"] and s.real is not None:
            ref = q.get("ref", [""])[0]
            s.item_gets.append(ref)
            time.sleep(s.item_delay)
            item = s.items.get(ref) or s.real.item(ref)
            return self._json(200, item) if item else self._json(404, {"ok": False, "said": "This is not on your list any more."})
        if parts and parts[0] == "status" and s.status is not None:
            if len(parts) == 1:
                s.status_gets += 1
                return self._json(200, {**s.status, "details": s.status_details_ok})
            if not s.status_details_ok:
                return self._json(403, {"error": "Details show only in Tacitus on your own network."})
            if len(parts) == 2 and parts[1] in s.status_details:
                return self._json(200, s.status_details[parts[1]])
            return self._json(404, {"error": "no such condition"})
        if parts == ["push", "vapid"] and s.push:
            return self._json(200, {"key": STUB_VAPID})
        if parts == ["push", "subscriptions"] and s.push:
            return self._json(200, s.subscriptions)
        if parts == ["relay", "status"]:
            return self._json(200, {"enabled": True, "install_id": STUB_INSTALL, "connected": False,
                                    "relay_url": "https://relay.example.net",
                                    "bot_public": STUB_BOT_PUBLIC, "client_key": STUB_CLIENT_KEY,
                                    "pair_own": False, "pair_relay": s.relay_pairing, "relay_app": s.relay_pairing,
                                    "bundle": s.bundle_hash() if s.relay_pairing else None,
                                    "handoff": s.handoff, "hosted_app": STUB_HOSTED if s.handoff else ""})
        if parts == ["relay", "devices"] and s.relay_pairing:
            return self._json(200, s.devices)
        if parts == ["pair", "devices"] and s.paired is not None:
            return self._json(200, {"devices": s.paired, "token": True, "token_file": "/made/up/webchat-pair.token"})
        if parts == ["channels"]:
            return self._json(200, [s.channel_row(cid) for cid in list(s.channels)])
        if len(parts) == 3 and parts[0] == "channels" and parts[2] == "threads":
            s.list_gets.append(parts[1])
            before = q.get("before", [None])[0]
            return self._json(200, s.parents(parts[1], int(q.get("limit", ["50"])[0]),
                                             int(before) if before else None))
        if parts == ["everything"]:
            before = q.get("before", [None])[0]
            s.everything_gets.append(int(before) if before else None)
            return self._json(200, s.everything(int(q.get("limit", ["50"])[0]), int(before) if before else None))
        if len(parts) == 4 and parts[0] == "channels" and parts[2] == "threads":
            s.thread_gets.append((parts[1], parts[3]))
            rows = [s.view(m) for m in s.thread(parts[1], parts[3])]
            return self._json(200 if rows else 404, rows if rows else {"error": "no such thread"})
        if len(parts) == 2 and parts[0] == "files" and parts[1] in s.files:
            name, mime, data = s.files[parts[1]]
            return self._send(200, data, mime, {"Content-Disposition": f'attachment; filename="{name}"'})
        if parts == ["needs"]:
            return self._json(200, {"threads": s.needs()})
        if parts == ["requests"]:
            return self._json(200, s.requests(int(q.get("limit", ["40"])[0])))
        if parts == ["recent"]:
            return self._json(200, s.recent(int(q.get("limit", ["20"])[0])))
        if parts == ["search"]:
            text = q.get("q", [""])[0].strip()
            if not text:
                return self._json(400, {"error": "q is required"})
            return self._json(200, {"results": s.search(text, int(q.get("limit", ["50"])[0]),
                                                        q.get("channel", [""])[0] or None), "mode": "like"})
        if parts == ["find"]:
            text = q.get("q", [""])[0].strip()
            if not text:
                return self._json(400, {"error": "q is required"})
            return self._json(200, s.find_or_ask(text, int(q.get("limit", ["6"])[0])))
        if parts == ["events"]:
            return self._events(q)
        return self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        s = self.stub
        if path == "/_stub/emit":
            data = json.loads(self._body() or b"{}")
            return self._json(200, s.emit_bot(data.get("channel", DM), data.get("text", "Hello"),
                                              data.get("thread_key")))
        if not path.startswith(BASE + "/api/"):
            return self._json(404, {"error": "not found"})
        parts = [unquote(p) for p in path[len(BASE) + 5:].split("/")]
        if parts == ["pair"]:
            try:
                token = json.loads(self._body() or b"{}").get("token")
            except ValueError:
                token = None
            if s.pair_token and token == s.pair_token:
                cookie = f"ea_web={token}; Path={BASE}; HttpOnly; SameSite=Strict"
                return self._json(200, {"ok": True}, {"Set-Cookie": cookie})
            return self._json(401, {"error": "not the owner"})
        if not self._owner():
            return self._json(401, {"error": "not the owner"})
        if parts == ["pair", "code"] and s.paired is not None:
            self._body()
            s.pair_codes_made += 1
            link = f"https://host.example.test/chat/#tp={'c0de' * 8}"
            return self._json(200, {"link": link, "qr": link, "expires": time.time() + 600})
        if parts == ["pair", "devices", "remove"] and s.paired is not None:
            did = json.loads(self._body() or b"{}").get("device")
            s.paired_removed.append(did)
            s.paired = [d for d in s.paired if d["id"] != did]
            return self._json(200, {"removed": [did]})
        if len(parts) == 3 and parts[:1] == ["status"] and parts[2] == "read" and s.status is not None:
            self._body()
            if not s.status_details_ok:
                return self._json(403, {"error": "Details show only in Tacitus on your own network."})
            cond = next((c for c in s.status["conditions"] if c["id"] == parts[1] and c.get("read")), None)
            if cond is None:
                return self._json(404, {"error": "no such condition"})
            s.status_reads.append(parts[1])
            rest = [c for c in s.status["conditions"] if c is not cond]
            worst = max((c["level"] for c in rest), key=["ok", "warn", "problem"].index, default="ok")
            now = time.time()
            ended = {"key": f"{cond['id']}@{int(cond.get('since') or now)}", "id": cond["id"], "level": cond["level"],
                     "title": cond["title"], "line": cond["line"], "since": cond.get("since"), "until": now,
                     "how": "read", "changes": [], "details": True}
            s.set_status({**s.status, "conditions": rest, "level": worst,
                          "line": rest[0]["title"] if len(rest) == 1 else f"{len(rest)} things need a look" if rest else "All good",
                          "history": [ended, *[e for e in s.status.get("history", []) if e["id"] != cond["id"]]]})
            return self._json(200, s.status)
        if parts == ["status", "seen"] and s.status is not None:
            self._body()
            s.status_seen += 1
            s.set_status({**s.status, "news": 0})
            return self._json(200, {**s.status, "details": s.status_details_ok})
        if parts == ["intake"]:
            # A drop with no conversation chosen, as the bot takes it (web_intake).
            got = self._parts()
            fields = {name: (fname, data) for name, fname, data in got}
            files = [(fname, data) for name, fname, data in got if name == "file"]
            if not files or any(fname is None for fname, _d in files):
                return self._json(400, {"error": "a file part is required"})
            if len(files) > 10:
                return self._json(400, {"error": "Send at most 10 files at once."})
            if fields.get("thread_key", (None, b""))[1].strip():
                return self._json(400, {"error": "An intake starts its own conversation; it takes no thread_key."})
            return self._json(200, s.intake(files, fields.get("text", (None, b""))[1].decode(),
                                            fields.get("nonce", (None, b""))[1].decode() or None))
        if len(parts) == 3 and parts[0] == "channels" and parts[2] in ("archive", "unarchive"):
            return self._json(*s.change_room(parts[1], archived=parts[2] == "archive"))
        if len(parts) == 3 and parts[0] == "channels" and parts[2] in ("mute", "unmute"):
            return self._json(*s.change_room(parts[1], muted=parts[2] == "mute"))
        if len(parts) == 3 and parts[0] == "channels" and parts[1] in s.channels:
            if parts[2] == "messages":
                data = json.loads(self._body() or b"{}")
                if s.refuse_posts > 0:
                    s.refuse_posts -= 1
                    s.refused_posts.append(data)
                    return self._json(503, {"error": "restarting"})
                if not str(data.get("text") or "").strip():
                    return self._json(400, {"error": "empty message"})
                s.post_taps.append(data.get("tap") is True)  # the app's mark on a canned send
                return self._json(200, s.post(parts[1], data["text"], data.get("thread_key"),
                                              nonce=data.get("nonce")))
            if parts[2] == "files":
                # One `file` part or several: the first file's row carries the text,
                # the others follow it in the same thread, as the bot stores them.
                got = self._parts()
                fields = {name: (fname, data) for name, fname, data in got}
                files = [(fname, data) for name, fname, data in got if name == "file"]
                if not files:
                    return self._json(400, {"error": "no file"})
                text = fields.get("text", (None, b""))[1].decode()
                tk = fields.get("thread_key", (None, b""))[1].decode() or None
                nonce = fields.get("nonce", (None, b""))[1].decode() or None
                s.uploads.append({"channel": parts[1], "text": text, "thread_key": tk, "nonce": nonce,
                                  "files": [(fname, data) for fname, data in files]})
                refs = []
                for fname, data in files:
                    fid = f"f{len(s.files) + 1}"
                    mime = "image/png" if data.startswith(b"\x89PNG") else "application/octet-stream"
                    s.files[fid] = (fname or "upload", mime, data)
                    refs.append(s.file_ref(fid))
                first = s.post(parts[1], text, tk, file=refs[0], nonce=nonce)
                for ref in refs[1:]:
                    s.add(parts[1], "", author="owner", kind="file", thread_key=first["thread_key"], file=ref,
                          event="file")
                return self._json(200, first)
        if len(parts) == 2 and parts[0] == "settings" and parts[1] in s.pages:
            body = json.loads(self._body() or b"{}")
            s.page_posts.append((parts[1], body))
            got = (s.on_page_post and s.on_page_post(parts[1], body)) or s.pages[parts[1]]
            return self._json(got[0], {"error": got[1]}) if isinstance(got, tuple) else self._json(200, got)
        if parts == ["settings", "debug"] and "debug" in s.settings:
            return self._json(*s.set_debug(json.loads(self._body() or b"{}")))
        if parts == ["settings", "details"] and "details" in s.settings:
            return self._json(*s.set_details(json.loads(self._body() or b"{}")))
        if parts == ["settings", "quick"] and "quick" in s.settings:
            return self._json(*s.set_quick(json.loads(self._body() or b"{}")))
        if parts in (["home", "act"], ["home", "undo"], ["home", "deeper"]) and s.real is not None:
            body, after = json.loads(self._body() or b"{}"), None
            if parts[1] == "act":
                out, after = s.home_act(body)
            elif parts[1] == "undo":
                s.undos.append(body)
                out = s.real.undo(body.get("token", ""))
            else:
                if str(body.get("ref") or "").startswith("letter:"):
                    s.deeper_posts.append(body["ref"])  # case_briefing's start (home_deeper's stand-in records its own)
                out = s.real.deeper(body.get("ref", ""))
            self._json(200, out) if out else self._json(404, {"ok": False, "said": "This is not on your list any more."})
            return after() if after else None
        if parts == ["home", "here"] and s.home is not None:
            body = json.loads(self._body() or b"{}")
            s.heres.append(body)
            return self._json(200, {"ok": True, "said": "Tacitus uses this place until you are back."})
        if parts == ["home", "commute"] and s.home is not None:
            body = json.loads(self._body() or b"{}")
            s.commute_posts.append(body)
            time.sleep(s.commute_delay)
            return self._json(200, s.commute_answer(body) if s.commute_answer else {"ok": True})
        if parts == ["settings", "passkey"] and "passkey" in s.settings:
            body = json.loads(self._body() or b"{}")
            s.passkey_posts.append(body)
            s.passkey = {**s.passkey, "pending": {"code": "1A2B-3C4D", "at": 0}}
            return self._json(200, s.passkey)
        if parts == ["settings", "sky"] and s.sky is not None:
            body = json.loads(self._body() or b"{}")
            s.sky_posts.append(body)
            time.sleep(s.sky_delay)
            ok = {"sky": ("off", "sky", "weather"), "temp": ("F", "C"), "wind": ("mph", "kmh"),
                  "scenery": ("match", *(c["id"] for c in s.sky.get("sceneries", []))), "still": (True, False),
                  "follow": (True, False)}
            for k, v in body.items():
                if k == "place" and isinstance(v, dict):
                    try:
                        s.sky["place"] = {"name": v.get("name", ""), "lat": float(v["lat"]), "lon": float(v["lon"])}
                        s.sky["note"] = ""
                    except (KeyError, TypeError, ValueError):
                        return self._json(400, {"error": "Latitude and longitude are numbers, like 40.01 and -105.27."})
                elif (v is True or v is False) == (k in ("still", "follow")) and v in ok.get(k, ()):
                    s.sky[k] = v
                    if k == "scenery":  # the matched land shows only with Match my place
                        s.sky["matched"] = "Matched to your place: City." if v == "match" else ""
                else:
                    return self._json(400, {"error": f"The sky has no setting named {k!r}."})
            return self._json(200, {**s.sky, "saved": True})
        if parts == ["settings", "closed"] and s.unasked is not None:
            body = json.loads(self._body() or b"{}")
            s.unasked_posts.append(body)
            return self._json(*s.unasked_change(body))
        if parts == ["settings", "tidy"] and s.tidy is not None:
            body = json.loads(self._body() or b"{}")
            s.tidy_posts.append(body)
            if body.get("mode") not in ("report", "apply", "off"):
                return self._json(400, {"error": "The tidy takes Report, On or Off."})
            s.tidy["mode"] = body["mode"]
            return self._json(200, {**s.tidy, "saved": True})
        if parts == ["settings", "transcripts"] and s.transcripts is not None:
            body = json.loads(self._body() or b"{}")
            s.transcript_posts.append(body)
            return self._json(*s.transcripts_change(body))
        if parts == ["settings", "home"] and "home" in s.settings:
            body = json.loads(self._body() or b"{}")
            s.home_posts.append(body)
            ok = {"briefing": ("both", "home", "post"), "answers": ("thread", "home", "requests")}
            if not body or any(body[k] not in ok.get(k, ()) for k in body):
                return self._json(400, {"error": "Home has no such setting."})
            if body.get("answers") == "requests":  # an older copy's In Action requests: gathered, On Home
                body = {**body, "answers": "home"}
            s.home_settings.update(body)
            if "answers" in body:
                s.one_list = True  # the bot reads it at once
                s.cards_in_thread = body["answers"] == "thread"
            return self._json(200, {**s.home_settings, "saved": True})
        if parts == ["settings", "notify"] and "notify" in s.settings:
            body = json.loads(self._body() or b"{}")
            s.notify_posts.append(body)
            for key, value in body.items():
                if key in NOTIFY_NAMES and not isinstance(value, bool):
                    return self._json(400, {"error": f'"{NOTIFY_NAMES[key]}" takes on or off.'})
                if key == "quiet" and value not in ("queue", "send"):
                    return self._json(400, {"error": 'Quiet hours take "Hold until morning" or "Send anyway".'})
                if key not in NOTIFY:
                    return self._json(400, {"error": f"Tacitus has no notification setting named {key!r}."})
            s.notify.update(body)
            return self._json(200, {**s.notify, "saved": True})
        if parts == ["settings", "routing"] and "routing" in s.settings:
            body = json.loads(self._body() or b"{}")
            s.settings_posts.append(body)
            rows = {r["task"]: r for r in s.routing["rows"]}
            # a preset: applied by its name (every row to its hosted model, on the
            # preset's own), or the table in force kept under a new name
            preset = body.get("preset")
            if isinstance(preset, dict):
                name = str(preset.get("save") or "")
                s.routing["presets"].append({"name": name, "label": name, "note": "", "builtin": False})
                s.routing["preset_now"] = name
                return self._json(200, {**s.routing, "simple": simple(s.routing, s.ready), "saved": True, "notes": []})
            if isinstance(preset, str):
                model = {"claude": "claude", "codex": "codex"}.get(preset, s.routing["hosted_default"])
                s.routing.update(hosted_default=model, preset_now=preset)
                for row in rows.values():
                    if len(row["hosted_allowed"]) > 1:
                        row.update(hosted=model, hosted_name=STUB_NAMES[model], hosted_source="default",
                                   runs_on=STUB_NAMES[model])
                return self._json(200, {**s.routing, "simple": simple(s.routing, s.ready), "saved": True,
                                        "notes": ["Reading your mail stays on Auto while you keep some mail "
                                                  "away from hosted models."]})
            for task, value in (body.get("tasks") or {}).items():
                if value not in rows[task]["allowed"]:
                    return self._json(400, {"error": f'"{rows[task]["label"]}" always stays on Claude or Codex: '
                                                     "these are judgment calls, so your own model never makes them."})
            for task, model in (body.get("hosted") or {}).items():
                if model not in rows[task]["hosted_allowed"] + ["default"]:
                    return self._json(400, {"error": f'"{rows[task]["label"]}" has no hosted model of its own to pick.'})
            if body.get("hosted_default") and body["hosted_default"] not in STUB_NAMES:
                return self._json(400, {"error": "The hosted model is Claude or Codex."})
            # the switch moves every task that follows it; "default" makes a task follow it again
            s.routing["hosted_default"] = body.get("hosted_default") or s.routing["hosted_default"]
            picked = {t: r["hosted"] for t, r in rows.items() if r["hosted_source"] == "override"}
            picked.update(body.get("hosted") or {})
            moves = {}
            for task, row in rows.items():
                if len(row["hosted_allowed"]) > 1:
                    own = picked.get(task, "default") != "default"
                    model = picked[task] if own else s.routing["hosted_default"]
                    row["hosted_source"] = "override" if own else "default"
                    if model != row["hosted"]:
                        moves[task] = model
            for task, value in (body.get("tasks") or {}).items():
                rows[task]["value"] = value
                if value != "auto":
                    rows[task].update(effective=value, why="set to your own model" if value == "local"
                                      else f"set to {STUB_NAMES[rows[task]['hosted']]}",
                                      runs_on="your own model" if value == "local"
                                      else STUB_NAMES[rows[task]["hosted"]])
            for task, model in moves.items():
                rows[task].update(hosted=model, hosted_name=STUB_NAMES[model])
                if rows[task]["effective"] == "hosted":
                    rows[task]["runs_on"] = STUB_NAMES[model]
                    if rows[task]["value"] == "auto":
                        rows[task]["why"] = f"Auto picked {STUB_NAMES[model]}"
                    rows[task]["hosted_note"] = (ROUTING["rows"][3]["hosted_note"] if model == "codex" else "")
            return self._json(200, {**s.routing, "simple": simple(s.routing, s.ready), "saved": True})
        if parts == ["diag"]:
            s.diags.append(json.loads(self._body() or b"{}"))
            return self._json(200, {"ok": True})
        if parts == ["push", "seen"] and s.push:
            body = json.loads(self._body() or b"{}")
            s.seen.append(body)
            if not isinstance(body.get("tag"), str) or not body["tag"]:
                return self._json(400, {"error": "tag is required"})
            return self._json(200, {"ok": True, "owed": False})
        if parts == ["push", "subscribe"] and s.push:
            s.subscribed.append(json.loads(self._body() or b"{}"))
            return self._json(200, {"ok": True})
        if parts == ["push", "revoke"] and s.push:
            body = json.loads(self._body() or b"{}")
            s.revokes.append(body)
            s.subscriptions = [r for r in s.subscriptions if r.get("id") != body.get("id")]
            return self._json(200, {"ok": True})
        if parts == ["push", "unclosed"] and s.push:
            body = json.loads(self._body() or b"{}")
            s.sweeps.append(body)
            tags, s.unclosed = s.unclosed, []           # the bot drops what it answers
            return self._json(200, {"ok": True, "tags": tags})
        if parts == ["relay", "approve"] and s.relay_pairing:
            body = json.loads(self._body() or b"{}")
            s.approvals.append(body)
            for d in s.devices:
                if d["id"] == body.get("device"):
                    d.update(pending=False, cards_allowed=body.get("cards") is True)
            return self._json(200, {"ok": True})
        if parts == ["relay", "handoff"] and s.handoff:
            s.handoffs.append(json.loads(self._body() or b"{}"))
            return self._json(200, {"code": "ABCDE-FGHJK", "expires": int(time.time()) + 600, "access": "chat",
                                    "pairing": STUB_HANDOFF_PAIRING,
                                    "open": STUB_HOSTED + "?relay=https%3A%2F%2Frelay.example.net"})
        if parts == ["relay", "pair"] and s.relay_pairing:
            body = json.loads(self._body() or b"{}")
            s.pairs.append(body)
            if body.get("via") != "relay":
                return self._json(409, {"error": "the link would not open the app on the bot's "
                                                 "own origin: set public_url in the web block"})
            link = "https://relay.example.net/#tr2=" + _b64(json.dumps({
                "v": 2, "r": "https://relay.example.net", "i": STUB_INSTALL, "k": STUB_BOT_PUBLIC,
                "c": STUB_CLIENT_KEY, "p": "0" * 32, "s": _b64(bytes(32)),
                "x": int(time.time()) + 600, "b": s.bundle_hash(), "a": "https://relay.example.net/"}))
            return self._json(200, {"link": link, "qr": link, "expires": int(time.time()) + 600,
                                    "origin": "relay", "bundle": s.bundle_hash(), "access": "chat"})
        if len(parts) == 3 and parts[0] == "channels" and parts[2] == "read":
            s.read_posts.append({"channel": parts[1], "thread_key": ""})
            if parts[1] not in s.channels:
                return self._json(404, {"error": "no such channel"})
            return self._json(200, s.mark_channel_read(parts[1]))
        if len(parts) == 5 and parts[0] == "channels" and parts[2] == "threads" and parts[4] == "read":
            body = json.loads(self._body() or b"{}")
            s.read_posts.append({"channel": parts[1], "thread_key": parts[3], **body})
            upto = body.get("upto")
            if upto is not None and (isinstance(upto, bool) or not isinstance(upto, int) or upto < 0):
                return self._json(400, {"error": "upto is the seq of a message"})
            out = s.mark_read(parts[1], parts[3], upto)
            return self._json(200, out) if out else self._json(404, {"error": "no such thread"})
        if len(parts) == 4 and parts[0] == "threads" and parts[3] == "state":
            body = json.loads(self._body() or b"{}")
            s.state_posts.append({"channel": parts[1], "thread_key": parts[2], **body})
            rows = s.thread(parts[1], parts[2])
            if not rows:
                return self._json(404, {"error": "no such thread"})
            if body.get("state") not in ("done", "needs_you", "waiting"):
                return self._json(400, {"error": "state must be done, needs_you or waiting"})
            s.set_state(parts[1], parts[2], body["state"], "owner", "You set this.")
            return self._json(200, s.row(rows[0]))
        if len(parts) == 4 and parts[0] == "messages" and parts[3] == "react":
            return self._json(*s.own("react", parts[1], parts[2], json.loads(self._body() or b"{}")))
        if len(parts) == 2 and parts[0] == "modals":
            body = json.loads(self._body() or b"{}")
            s.modal_saves.append({"trigger": parts[1], **body})
            return self._json(200, {"ok": True})
        if len(parts) == 4 and parts[0] == "cards" and parts[3] == "actions":
            body = json.loads(self._body() or b"{}")
            if s.proof_ask is not None and "proof" not in body:
                return self._json(428, {"error": "Confirm this send on your device.", "proof": s.proof_ask})
            if s.proof_ask is not None and "pass" in (body.get("proof") or {}) and body["proof"]["pass"] != s.day_pass:
                s.passes_refused.append(body["proof"]["pass"])
                return self._json(428, {"error": "Confirm this send on your device.", "pass_ended": True})
            grant = {"pass": s.day_pass} if s.day_pass and "assertion" in (body.get("proof") or {}) else {}
            got = s.click(parts[1], parts[2], body)
            if isinstance(got, str):
                return self._json(400, {"error": got})
            if got:
                return self._json(200, {"ok": True, "trigger": "web:" + str(body.get("action_id")), **grant})
            return self._json(404, {"error": "no such card"})
        return self._json(404, {"error": "not found"})

    def do_PATCH(self) -> None:
        path = urlsplit(self.path).path
        if not self._owner():
            return self._json(401, {"error": "not the owner"})
        parts = [unquote(p) for p in path[len(BASE) + 5:].split("/")] if path.startswith(BASE + "/api/") else []
        if len(parts) == 2 and parts[0] == "channels":
            body = json.loads(self._body() or b"{}")
            if isinstance(body, dict) and set(body) == {"color"}:
                return self._json(*self.stub.change_room(parts[1], color=str(body["color"] or "").upper()))
            if isinstance(body, dict) and set(body) == {"pinned"}:
                return self._json(*self.stub.change_room(parts[1], pinned=body["pinned"]))
            name = " ".join(str(body.get("name") or "").split())
            if not name:
                return self._json(400, {"error": "Type a name for the room."})
            return self._json(*self.stub.change_room(parts[1], name=name))
        if len(parts) == 3 and parts[0] == "messages":
            return self._json(*self.stub.own("edit", parts[1], parts[2], json.loads(self._body() or b"{}")))
        return self._json(404, {"error": "not found"})

    def do_DELETE(self) -> None:
        parts = [unquote(p) for p in urlsplit(self.path).path[len(BASE) + 5:].split("/")]
        if not self._owner():
            return self._json(401, {"error": "not the owner"})
        if len(parts) != 3 or parts[0] != "messages":
            return self._json(404, {"error": "not found"})
        return self._json(*self.stub.own("remove", parts[1], parts[2], {}))

    def _static(self, name: str) -> None:
        brand = self.stub.brand or {}
        if brand.get("manifest") and name == brand["manifest"]:
            doc = json.loads((WEBUI / "manifest.webmanifest").read_text())
            doc.update(name=brand["product"], short_name=brand["product"])
            return self._send(200, json.dumps(doc).encode(), "application/manifest+json")
        path = (WEBUI / name).resolve()
        if path.parent not in (WEBUI, WEBUI / "scenery") or not path.is_file():  # the app's files, and its sceneries
            return self._json(404, {"error": "not found"})
        down = self.stub.files_down.get(path.name)
        if isinstance(down, list):
            down = down.pop(0) if down else None
        if down:
            return self._send(down, b"Bad gateway", "text/plain")
        data = self.stub.files_served.get(path.name, None)
        self._send(200, path.read_bytes() if data is None else data,
                   TYPES.get(path.suffix, "application/octet-stream"),
                   {"Content-Security-Policy": CSP} if path.suffix == ".html" else None)

    def _events(self, q: dict) -> None:
        s = self.stub
        header = self.headers.get("Last-Event-ID")
        last = header or q.get("since", [""])[0]
        with s.cond:
            stream = {"last_event_id": header, "since": q.get("since", [None])[0], "sent": 0}
            s.streams.append(stream)
            refuse = s.refuse_streams > 0
            s.refuse_streams -= refuse
            sent = int(last) if str(last).isdigit() else s.eseq
            generation = s.generation
        if refuse:
            return self._json(503, {"error": "stream refused"})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(b"retry: 300\n\nevent: ping\ndata: {}\n\n")
            self.wfile.flush()
            while True:
                with s.cond:
                    # A drop during a write below woke no one here, so it is looked for before the wait.
                    if not any(e[0] > sent for e in s.events) and not s.closed and s.generation == generation:
                        s.cond.wait(timeout=s.ping_s)
                    while generation <= s.frozen and not s.closed:
                        s.cond.wait(timeout=1)
                    if s.closed or s.generation != generation:
                        return
                    todo = [e for e in s.events if e[0] > sent]
                if not todo:
                    self.wfile.write(b"event: ping\ndata: {}\n\n")
                for seq, typ, data in todo:
                    s.lag()
                    self.wfile.write(f"id: {seq}\nevent: {typ}\ndata: {json.dumps(data)}\n\n".encode())
                    sent = seq
                self.wfile.flush()
                stream["sent"] = sent
        except (BrokenPipeError, ConnectionResetError):
            return


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        # A page that went before its answer (a test's end, a reload) needs no
        # traceback: a handler thread still writing one to stderr as the test
        # process exits stops the interpreter with a fatal error.
        import sys
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


def serve(port: int = 0, **kw) -> tuple[ThreadingHTTPServer, Stub]:
    """Start a stub on 127.0.0.1 in a daemon thread; (server, stub). The
    caller stops it with `stop(server, stub)`."""
    stub = Stub(**kw)
    handler = type("StubHandler", (Handler,), {"stub": stub})
    server = Server(("127.0.0.1", port), handler)
    # stop() waits for the loop to see its shutdown, which it checks once per
    # poll: 50 ms, not the default half second, at the end of every test.
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return server, stub


def stop(server: ThreadingHTTPServer, stub: Stub) -> None:
    stub.close()
    server.shutdown()
    server.server_close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=8471)
    ap.add_argument("--tick", type=float, default=0.0, help="post a bot message every N seconds")
    ap.add_argument("--pair-token", default=None, help="require pairing with this token")
    ap.add_argument("--sign", action="store_true", help="sign the app's files as the bot does")
    args = ap.parse_args()
    server, stub = serve(args.port, tick=args.tick, pair_token=args.pair_token, sign=args.sign)
    print(f"stub web chat on http://127.0.0.1:{server.server_address[1]}{BASE}/", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        stop(server, stub)


if __name__ == "__main__":
    main()
