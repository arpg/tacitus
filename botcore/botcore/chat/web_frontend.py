"""The Tacitus web chat: a ChatFrontend the bot process serves itself.

docs/webchat.md is the contract. The bot serves a small web app and a
JSON API over HTTP on loopback; the owner reaches it through a proxy on
their tailnet (`tailscale serve`, which adds the identity header) or by
pairing a browser with a token. Nothing here talks to another server.

The store is one SQLite file (`webchat.sqlite`): channels, messages, the
event log the browser streams, uploaded files and the read marks (one
per thread over a floor per channel). Uploads sit beside it under
`webchat-files/`. Every write to a message or a channel, and each read
that changes the unread counts, appends an event in the same transaction
and hands it to each open event stream, so a browser that reconnects
with `Last-Event-ID` replays exactly what it missed.

Read state lives here alone (docs/webchat.md, Unread): a thread's unread
count is the bot's live messages after the latest of the channel's floor,
the thread's read mark and the owner's last live message in the thread; a
channel's is the sum over its threads. No GET moves a mark. The app posts
the thread the owner looks at (`POST /api/channels/<c>/threads/<t>/read`),
and the `read` event carries the channel's new counts to every open app.

Several processes write one store (docs/webchat.md, CLI senders). The
bot serves it. A command-line sender in an owner process (chat_notify,
chat_upload, a cron lane's post) opens it writer-only: `start()` opens
the store and serves nothing, and its mirrors write their rows and
events into the same tables under the primary's ids. SQLite takes one
writer at a time, so the event seqs commit in order. The serving store
hands its own events to the streams at once; a tail thread reads the
log every `tail_s` seconds (one `SELECT MAX(seq)` when nothing is new)
and hands on the events another process appended, in seq order and as
the same JSON. The store keeps the last seq it handed on, so no event
reaches a stream twice. The same thread posts the scheduled posts a
sender queued (`scheduled_posts`, chat.direct.schedule_direct on the web
chat alone) once they are due. A process that is not the owner's never
opens the owner-private store: its posts reach the primary only
(chat.load_frontend).

Identity, standalone: the owner is "owner", the bot is "bot"; messages
are `w<seq>`, a thread is `t<seq of its first message>`, rooms are
`r<n>`, files `f<n>`; the EA channel is `main` and the DM is `dm`. In
shadow mode (docs/webchat.md, Shadow mode) the composite writes through
the `mirror_*` methods with the primary's ids and the store mints none;
the owner's web input goes to `self.inbound` instead of the registry.
Standalone, the scheduling channel is `sched` (name "Scheduling") unless
the web block turns it off (`"sched": false`); `sched_channel` names it,
and is "" in shadow mode, where the composite gives the primary's.
The history the composite copies in when it starts goes in quietly
(`quiet=True`): a history row has no event of its own, never counts as
unread, and never goes before a newer row of its thread.

Outbound text is the LLM's Slack mrkdwn, converted to Markdown
(chat.text.mrkdwn_to_markdown), so the web app renders one Markdown
subset. A card is stored as `dataclasses.asdict` JSON and
the web app draws it; a click carries only the action id, and the value
the core receives is the one stored with the card.

The HTTP layer is `http.server.ThreadingHTTPServer` on a daemon thread,
with a cap on open connections and a 30-second socket timeout. Static
files come from `webui/` beside this module without auth; every `/api/`
route needs the owner (the Tailscale login header on a connection from
tailscaled itself, or the pairing cookie). Before that, an `/api/`
request must name this server in `Host` (public_url's host and port, or
the loopback port; on the Tailscale daemon's own connection to the Unix
socket the name is the `X-Forwarded-Host` it sets, effective_host), must not come from another site (`Sec-Fetch-Site`),
and a POST or a PATCH must carry the exact `Origin` of public_url (a loopback
client without the identity header may use the loopback origin). The
app is one per origin: a page from another port of the same host (a
deck) is another origin and is refused. Standard library only, except
Web Push (web_push.py), which needs the `cryptography` package and is
off without it: a new card, a bot message in the DM, a morning briefing
or an afternoon update, the bot's answer in a conversation the owner
wrote in (web_push_policy) and a loud alert (`notify`) reach the browsers
that turned notifications on, even with the app closed. A thread done
with anywhere sends a clear that closes its notifications to each other
browser a push under it reached (`_clear_thread`): the owner's own
message in it, here or mirrored (`_owner_wrote`); a page of the app that
shows it, push on there or not (`/api/push/seen`, `web_seen`); its card
settled here or on the primary (`_card_settled`); and the owner marking
it done (`web_set_state`). A browser no clear reaches (Apple's push
service takes none; one past its budget is skipped) keeps the tag as
unclosed: its next push carries the tag to close, and the app's sweep
closes it when the app opens (`/api/push/unclosed`).

The bot serves only a chat block it can trust (`trusted_config`, set by
chat.load_frontend when the block came from the owner-private chat.json)
and only from a store directory and pairing token file that this user
owns, that no other user can read, and that lie outside the resident's
tree (`untrusted_roots`). Otherwise start() refuses: standalone it
raises; under a ShadowFrontend it logs why and the bot runs on its
primary alone.

A `relay` block in the web block starts the relay client
(relay_client.start_relay, docs/webchat-relay.md) once the server runs:
a phone off the tailnet reaches this server through a public relay that
sees only ciphertext. The owner manages it from their own web chat (the
tailnet, or this machine) under `/api/relay/` (pair, approve, revoke): a
phone pairs on the bot's own origin, or on the relay's copy of the app
with the signed bundle's hash in the link; a computer pairs on the hosted
copy of the app with a handoff code (`POST /api/relay/handoff`). A
relayed request (`X-Tacitus-Relay`) never reaches those routes or
`/api/pair`, but for four from an approved phone paired on the bot's own
origin, which the relay client marks (`X-Tacitus-Relay-Device`): start a
handoff, list the devices, and approve or remove a computer that phone
handed off. `/api/me` tells the app whether its
requests may confirm a card (`X-Tacitus-Relay-Cards`) and which device
routes it reaches (`owner_routes`). A new device is announced in the DM
channel, and so is a handoff or an approval made through the relay;
removing one drops its push subscriptions.

The Claude button: the host's `claude_set_up` says whether Claude is set up
on the computer; `/api/me` carries the answer as `claude`, and the app
shows a conversation's Claude button only when it is true. Home shows its
commute card by the same answer (`claude_on`).

Rooms: the host's `rooms_enabled` says whether the install opens project
rooms at all; `/api/me` carries the answer as `rooms`, and the app shows
its New room button only when it is true. The owner renames a room (`PATCH /api/channels/<id>`), archives
it and brings it back (`POST /api/channels/<id>/archive`, `/unarchive`)
from the app; the fixed places (the EA channel, the DM, Scheduling, the
digests) refuse. Standalone the store row changes, with its `channel`
event, and a rename reaches the core as a `channel_rename` message, as a
Slack rename does, so the room registry keeps the name. In
shadow mode the composite makes the change on the primary
(`inbound("rename" | "archive", channel=..., ...)`) and writes the row
here; a primary that cannot rename refuses in words the app shows.
The owner mutes and unmutes a room, Scheduling or the digests (`POST
/api/channels/<id>/mute`, `/unmute`); the EA channel and the DM refuse. A
muted channel's unread count adds nothing to the menu badge or the tab
title, the channel does not rise in the drawer, and its conversations
stay out of Recent. A digest channel starts muted, and so does the health
channel (the web block's `notify.health`) once per store; an unmute stays.
The mute is this app's alone: shadow mode does not tell the primary.

Debug mode: the host sets `debug_on`, a callable that says whether the
owner's debug mode is on. While it is off, `/api/channels` marks each
diagnostic channel (the health channel, when it is a room) `hidden`, and
the app leaves it out of the drawer and its count out of the menu badge;
its threads stay in the store. The host calls `debug_changed()` after a
change, and a `channel` event with `hidden` shows or hides it on every
open app.

Settings screens: the host registers a page in `settings_pages` (a name
and an object with `get()` and `save(body)`; the EA's routing table is
`routing`, model_routing.WebSettings, and the notification switches
`notify`, web_notify_settings.NotifySettings, which replaces
`push_settings` when it saves). `/api/me` lists the names, and
`/api/settings/<name>` answers the owner: GET is the page's data, POST
hands the JSON body to `save`, whose ValueError is a 400 with its text. A
`save` that takes `who` also gets the credential that signed the request
in (`cookie` or `header`) and the device a relayed request names, for its
change log.
A POST must pass the same Host, Sec-Fetch-Site and Origin checks as
every other, and a relayed one (`X-Tacitus-Relay`) is refused: settings
change only in the owner's own web chat. A page with `acts` changes no
setting: it goes with a card, so it is read and answered by a request
that may press that card's buttons, and by no other.

The state of a conversation (docs/webchat-state.md, thread_state.py):
the `thread_state` table holds one state per thread (needs_you, working,
waiting, done or none), set by a rule, the model or the owner, with an
event `thread_state` on each change. The threads route carries it,
`/api/needs` lists the threads that wait on the owner (activity.waits_on_you), and
`/api/threads/<channel>/<thread_key>/state` is the owner's override, a
chat action that a relayed device which may chat may take too. A host
that calls enable_thread_state() before start() gets the rules at once on
every change and the tick, on a thread of their own. `thread_origin`
records the notifier key of an automated post (chat_notify), which the
rules read. The states live in this store alone: nothing reaches the
primary in shadow mode.

Recent (docs/webchat.md, Recent): `/api/recent` lists the latest
conversations of every channel that is neither archived nor muted, newest
activity first, in one snapshot with `as_of`, so every device shows the
same list. A conversation is a thread the owner wrote in, or a briefing the
bot opened in the EA channel (is_conversation); a card's thread, a
briefing's slice in a room the owner has not answered, a notice and
anything in Action requests (the DM) but a thread the owner opened there
are not. A hidden channel's (Debug mode) are left out by the app.

Everything (docs/webchat.md, Everything): `/api/everything` pages the
threads of every conversation (the EA channel's and every open room's,
and Scheduling's that wait on the owner) in a channel's order, with
Active now beside the first page, in one snapshot (WebStore.everything).

Action requests (docs/webchat.md, Action requests): the DM channel takes
button presses only. Its row carries `waiting`, the cards whose buttons
still act there (thread_state._live), and its threads rows `waiting` per
thread. A typed message or upload posted to it goes to a new conversation
in the EA channel instead (WebFrontend._reroute), with the bot's line that
names the request it was written on. Needs you leaves out what waits on a
tap there: its own threads and a conversation whose only wait is its card
(thread_state.waits_on_tap).
The host's `conversation_names` (the names the owner gave conversations)
title the rows of Recent, the threads route, Needs you and search.

The owner's own actions (docs/webchat.md): `/api/search` reads the
FTS5 index `messages_fts` when this SQLite has FTS5, else the messages
with LIKE (`WebStore.search_mode`); the store writes the index beside each
change of a text, never by trigger. `/api/messages/<channel>/<id>/react`
toggles one of the owner's five reactions, kept in `owner_reactions` apart
from the bot's status marks; PATCH and DELETE on `/api/messages/<channel>/<id>`
edit (the old text kept in `edits`) or remove (the row kept, emptied,
`deleted_at` set) the owner's own text message in its first EDIT_WINDOW_S
seconds. They change this store alone, also in shadow mode.

At start the bot signs the app's files (web_bundle, docs/webchat.md, Code
integrity): every file under `webui/` and its sha256, and `headers.json`,
the security headers of the app's page (its policy among them), signed
with an Ed25519 key that lives in the relay key file (a key for this
process alone when no relay runs). It serves the signed manifest at
`<base>/manifest.sig.json` without auth and at `/api/bundle` (the route the
relay reaches), and each file it names at `/api/app/<file>`, where a phone
off the tailnet takes a new release; the app's service worker serves a
file only when it matches. A phone whose copy of the app checks posts the bundle hash to
`/api/relay/attest` through the relay, which records the check on the
device and grants nothing: an approved relay-origin device reads and
chats either way, and only the owner's approval with `cards` lets it
press card buttons. The bot logs a warning when a
file on disk no longer matches what it signed; `refresh_bundle()` signs
again.

Home (docs/webchat.md, Home): the screen the app opens on. The host's
`home` object builds it in code (what Tacitus did today, what is left,
the next gap in the calendar, what changed since the last visit, one
greeting line); `/api/home` serves it to any device that reads, for that
device's time zone, and a `home` event tells the open apps it changed.
Its tick runs on a thread of its own and marks the store (`home_tick`),
so a briefing handed to Home (chat_notify) shows there; its records sit
in the `meta` rows `home:<name>`.

A store that holds history imported from Zulip keeps it under the web
chat's own channel ids (`main`, `dm`, `sched`, `digests`, `r<n>`), with
the thread keys and message ids Zulip gave it. The store's `meta` row
`channel_redirects` maps each old channel id (`stream:<n>`) to its new
one; the API routes and the verbs take an old id as the new one
(`WebStore.canonical`), so a link or a reference made before the import
still reaches its conversation.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import collections
import hmac
import http.cookies
import http.server
import inspect
import json
import logging
import mimetypes
import os
import queue
import random
import re
import secrets
import select
import socket
import socketserver
import sqlite3
import stat
import struct
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import asdict
from dataclasses import replace as _replace
from datetime import datetime
from email.message import Message
from email.utils import collapse_rfc2231_value
from pathlib import Path
from typing import Any

from . import files as _files
from . import find as _find
from . import mac_peer
from . import names as _names
from . import owner_text as _owner_text
from . import relay_crypto, tailnet_source, web_bundle, web_push, web_push_policy
from .base import (
    AlreadyArchived,
    ChatError,
    ChatFrontend,
    Limits,
    NotArchived,
    NotSupported,
    RoomNameTaken,
)
from . import activity as _act
from . import thread_state as _ts
from . import card_text
from . import action_requests as _requests
from .cards import ConfirmationCard, action_text
from .picture_size import picture_size
from .text import mrkdwn_to_markdown
from .types import (
    THREAD_KEY_RE,
    WEB_TRIGGER,
    ActionEvent,
    ChannelInfo,
    FileRef,
    InboundMessage,
    MessageRef,
    RoomRef,
    Status,
    ViewEvent,
)

log = logging.getLogger("chat.web")

OWNER = "owner"
BOT = "bot"
TURN_CONTROL_PREFIX = "turn-running:"
TURN_CANCELLED = "turn-cancelled"
MAIN_ID, MAIN_NAME = "main", "ea"
DM_ID, DM_NAME = "dm", "dm"
# The scheduling channel the web chat makes when it runs alone, unless
# the web block says `"sched": false`: the proactive scheduler opens a
# conversation there for each scheduling request found in mail.
SCHED_ID, SCHED_NAME = "sched", "Scheduling"

STORE_FILE = "webchat.sqlite"
FILES_DIR = "webchat-files"
PAIR_FILE = "webchat-pair.token"
# A one-time pairing code (docs/webchat.md, Pairing): how long it lives,
# and the link fragment that carries it to the app.
PAIR_CODE_TTL_S = 600
PAIR_CODE_FRAGMENT = "tp"
PAIR_CODE_AGAIN = ("open Settings, then Pair a browser, in the chat on the computer, or run "
                   "python3 scripts/webchat-pair.py there, for a new code")
# One code is live at a time (a new one ends the one before), and at most
# this many are made per window.
PAIR_MINT_MAX = 6
PAIR_MINT_WINDOW_S = 600
# A code made more than this far in the wall clock's future is one the
# clock stepped back under: it is refused.
PAIR_CLOCK_SLACK_S = 5.0
# Wrong codes: at this many in the window the pairing log gets a line with
# the count, once per window, and the owner hears of it: one unread notice
# at a time, and at most one per PAIR_FAIL_NOTICE_EVERY_S. A wrong code
# closes nothing: a code is too long to guess, and the pause and the one
# attempt at a time bound the rate.
PAIR_FAIL_NOTICE = 5
PAIR_FAIL_WINDOW_S = 600
PAIR_FAIL_NOTICE_EVERY_S = 86400.0
# The pairing log gets at most one line per this long for pairing links
# refused in the owner's words.
PAIR_LINK_LINE_EVERY_S = 60.0
# What a browser paired with a one-time code is told when it asks for what
# only the sign-in on the owner's network or the pairing token may do.
CODE_PAIRED_REFUSED = ("This browser was paired with a one-time code, so it cannot {what}. Do that "
                       "in a browser signed in on your own network or with the pairing token.")
PAIR_OFF = "pairing is off here; the reason is in the bot's log"
# The cookie of a browser paired with a one-time code: `dv1.<id>.<secret>`,
# its secret kept as a hash in the store's pair_devices.
DEVICE_COOKIE_RE = re.compile(r"dv1\.([0-9a-f]{16})\.([A-Za-z0-9_-]{43})")
# A pairing link in text (the `#` may arrive percent-encoded): the owner's
# words that hold one are refused, and the code in it is ended.
PAIR_LINK_RE = re.compile(r"(?:#|%23)" + PAIR_CODE_FRAGMENT + r"=([A-Za-z0-9_-]{16,128})", re.I)
PAIR_LINK_REFUSED = ("That text holds a pairing link, so it was not sent and its code no longer "
                     "works. A pairing link opens only in the browser to pair, never in the chat.")
# The record of each code made, each browser paired and each one removed,
# beside the store in the owner-private directory. Never a code.
PAIR_LOG_FILE = "webchat-pairing.log"
PAIR_LOG_MAX_BYTES = 256 << 10
# The must-read notices of a pairing and of repeated wrong codes (status_light).
PAIRED_NOTICE = "browser-paired"
PAIR_FAILS_NOTICE = "pairing-attempts"
# The Unix socket tailscale serve may reach the chat on (Linux), beside the
# store in the owner-private directory (docs/security-model.md, Web chat).
UNIX_SOCKET_FILE = "webchat-serve.sock"
# The HTTPS port docs/SETUP.md publishes the chat on with tailscale serve.
WEB_SERVE_PORT = 8444
# The client address a request on the Unix socket carries in the handler.
UNIX_PEER = ("unix", 0)
# The kinds of host refusal on the Unix socket the log has said once:
# "daemon" (the daemon's own connection named a host this chat refuses) and
# "peer" (a forwarded host on a connection the peer check did not take for
# the daemon's).
_HOST_REFUSAL_LOGGED: set[str] = set()
# The web block's tailscale_header_tcp: the header over loopback TCP.
TCP_HEADER_MODES = ("auto", "on", "off")
# Seconds a reading of whether the assistant's account can use tailscaled's
# local API is kept.
BLOCKED_TTL_S = 10.0
# An install that ran the header over TCP before the release table and the
# local API proof keeps it on its earlier checks this long from its first
# start on this code (the store's meta TCP_GRACE_KEY), then the rules hold.
TCP_GRACE_S = 7 * 86400
TCP_GRACE_KEY = "tcp_header_grace_from"
TCP_GRACE_NOTICE_KEY = "tcp_header_grace_noticed"
# The must-read notice the light shows for that grace (status_light).
TCP_GRACE_NOTICE = "signin-grace"
# The primary ids of the owner's web messages (shadow mode), which the
# primary holds as the bot's: the history copy and chat_read take them as
# the owner's from this list, never from the text.
OWNER_IDS_FILE = "webchat-owner-ids.json"
OWNER_IDS_MAX = 5000
RELAY_KEY_FILE = "webchat-relay.json"
# The owner's overrides of a thread's state, one JSON line each, beside the
# store: labelled examples for scoring the model step (docs/webchat-state.md).
LABELS_FILE = "thread-state-labels.jsonl"
# The meta row that maps a channel's id in history imported from Zulip
# (`stream:<n>`) to its id now.
REDIRECTS_KEY = "channel_redirects"
COOKIE = "ea_web"
WEBUI_DIR = Path(__file__).resolve().parent / "webui"
# The app's own web manifest when the product has a name of its own
# (names.py, docs/brand.md): the bot writes it from manifest.webmanifest and
# signs it with the app's files, and the app points its Home Screen link at
# it. The files under webui/ stay the same on every install, so a copy of
# the app from the relay still matches the bot's signature.
BRAND_MANIFEST = "brand.webmanifest"

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8470
DEFAULT_BASE = "/chat"

# Seconds between the comment lines that keep an idle event stream open.
PING_S = 20.0
# How often an idle event stream checks that its client is still there: a
# client that left frees its connection slot within this, not at the ping.
GONE_CHECK_S = 1.0
# Seconds between the serving process's reads of the event log for the
# events another process (a command-line sender) appended.
TAIL_S = 1.0
# Events kept for replay; a browser away longer reloads its view.
EVENT_KEEP_S = 14 * 86400
# Events a stream may fall behind by before it is closed; the browser
# reconnects with Last-Event-ID and replays from the store.
STREAM_QUEUE = 2000
MAX_JSON_BYTES = 1 << 20
MAX_UPLOAD_BYTES = 50 << 20
# Files one upload takes: the first carries the text, the others follow it
# in the same thread, and the core gets them in one message.
MAX_UPLOAD_FILES = 10
MAX_TEXT_CHARS = 20000
COOKIE_MAX_AGE = 365 * 86400
# A paired browser's "last seen" is written at most this often.
DEVICE_SEEN_EVERY_S = 300.0
# The pairing route reads at most this many bytes.
MAX_PAIR_BYTES = 1024
# An error answer reads at most this much of an unread body first.
MAX_DRAIN_BYTES = 64 << 10
# A pairing token file holding a shorter token is refused.
MIN_PAIR_TOKEN = 16
# Seconds a request waits for the pairing lock before a 429.
PAIR_WAIT_S = 10.0
# Open connections the server takes at once; more are closed at once.
MAX_CONNECTIONS = 64
# Open connections one peer address other than loopback may hold at once,
# under MAX_CONNECTIONS; more from it are closed at once, so one client
# cannot take every slot. The web block's `peer_connections` changes it;
# 0 lifts it, for a proxy (every request then comes from the proxy's
# address) that limits each client itself.
MAX_PEER_CONNECTIONS = 8
# Socket reads and writes; a stalled client is dropped.
HANDLER_TIMEOUT_S = 30
# Seconds between the serving process's checks of the app's files against
# the manifest it signed (a changed file is logged once).
BUNDLE_CHECK_S = 15.0
# The title of a card's push: the card waits for a tap on Home.
CARD_PUSH_TITLE = "A card to tap"
# The title of one push for several new cards (one_push).
CARDS_PUSH_TITLE = "Cards to tap"
# The notifier key a relay notice in the DM opens its thread with: a new
# device, a handoff (web_push_policy: a notifier's thread in the DM pushes).
RELAY_ORIGIN = "relay"
# Threads the Needs you view lists at most.
NEEDS_CAP = 200
# Action requests: the answered requests one list carries at most (every
# waiting one goes), and the most one call may ask.
REQUESTS_LIMIT = 40
# The longest briefing a case's block carries (the host's plain text).
BRIEFING_CHARS = 6000
REQUESTS_CAP = 200
# The drawer's Recent list: the conversations it asks for, and the most one
# request may ask.
RECENT_LIMIT = 20
RECENT_CAP = 50
# Everything's list (docs/webchat.md, Everything): the channel kinds it
# holds (Scheduling's threads only where they wait on the owner), the
# threads Active now carries at most, and how long a reply keeps a thread
# there.
EVERYTHING_KINDS = ("main", "room")
ACTIVE_CAP = 30
ACTIVE_S = _act.ACTIVE_S
# Seconds the push_sent table keeps a text check (ten seconds count).
PUSH_SENT_KEEP_S = 7 * 86400
# Seconds push_shown keeps each push delivered to a browser, after its
# clear too: the record of what the owner's devices were shown, so a report
# of a notification ("it said 2 drafts are ready") can be traced.
PUSH_SHOWN_KEEP_S = 14 * 86400
# Seconds push_clears keeps a clear sent, for the daily cap.
PUSH_CLEARS_KEEP_S = 86400
# The owner's own reactions: a fixed set by Slack name, kept apart from the
# bot's status marks (`reactions`), which the thread states read.
OWNER_REACTIONS = {"+1": "\U0001f44d", "white_check_mark": "✅", "heart": "❤️",
                   "eyes": "\U0001f440", "joy": "\U0001f602"}
# Seconds after posting in which the owner may edit or remove a message.
EDIT_WINDOW_S = 15 * 60
# A bot message whose exact text the bot posted in the same thread this
# long ago or less, with no message of the owner's since, is not posted
# again (WebFrontend.post). Cards and files are not messages here.
REPEAT_WINDOW_S = 15 * 60
NONCE_TTL_S = 15 * 60
# A window (a modal) a card button opens (WEB_TRIGGER): the app waits up to
# MODAL_WAIT_S for the view and may save it within MODAL_TTL_S; a typed value
# is at most MODAL_TEXT_MAX characters, Slack's own limit for a text input.
MODAL_WAIT_S = 20
MODAL_TTL_S = 30 * 60
MODAL_TEXT_MAX = 3000
NONCE_MAX_CHARS = 64
# Search: the most hits one search answers, a hit's snippet, the longest query.
SEARCH_CAP = 200
SNIPPET_CHARS = 160
MAX_SEARCH_CHARS = 200
# Find or ask: the rows of one kind an answer carries, and how long the list
# of every conversation's name is kept while nothing new is posted.
FIND_LIMIT = 6
FIND_CAP = 30
FIND_TITLES_S = 30.0
# A search word as the index splits text: letters and digits.
_TERM_RE = re.compile(r"[^\W_]+")

# `digest` is a channel of automated digests for the owner alone: a host
# keeps a channel of that kind out of what its model reads.
KINDS = ("main", "sched", "dm", "room", "digest")
# The kinds a new channel of starts muted: its unread count adds nothing to
# the app's menu badge or its tab title, it does not rise in the drawer, and
# its conversations stay out of Recent (WebStore.recent). The owner mutes or
# unmutes any channel but the EA channel and the DM (MUTE_FIXED) from its menu.
MUTED_KINDS = frozenset({"digest"})
MUTE_FIXED = frozenset({"main", "dm"})
# The meta key that records the one default mute of the health channel (the
# web block's notify.health): an unmute after it stays.
MUTE_DEFAULT_KEY = "muted_default:"
# Channel ids the app's routes take for their own (`#/needs`, the Needs you
# view): no channel may have one.
RESERVED_CHANNEL_IDS = frozenset({"needs", "status"})
# A room's color in the app's menu (docs/webchat.md, Rooms): the grid of
# six columns the color menu shows, the greys last. A new room gets one of
# the first 24 at random; the owner picks any of them from the room's menu.
# A project's status in the store (project_store): the explorer shows active ones first.
PROJECT_STATUSES = ("active", "dormant", "closed", "completed")
ROOM_COLORS = (
    "#56C1FF", "#73FDEA", "#88FA4E", "#FFF56D", "#FF968D", "#FF8AD8",
    "#00A2FF", "#16E7CF", "#61D836", "#FFD932", "#FF644E", "#FF42A1",
    "#0076BA", "#00AB8E", "#1DB100", "#FEAE00", "#EE220C", "#D31876",
    "#004D80", "#006C65", "#017100", "#F27200", "#B51800", "#970E53",
    "#FFFFFF", "#D6D5D5", "#929292", "#5E5E5E", "#000000")
# The longest room name the owner may give a room from the app; a room
# that lives on Slack in shadow mode takes it too.
ROOM_NAME_MAX = 60
EVENT_TYPES = ("message", "update", "reaction", "card", "status", "file", "channel",
               "thread_state", "release", "read", "light", "home", "home-item")
# The status light (docs/webchat.md, Status light): the meta keys of the
# host's record of what it showed and of its tick, the push tag of its
# notifications (one on a device at a time; a recovery clears it), how
# often the tick runs, the notices kept, and the words a device that may
# not see the details reads.
LIGHT_MEMORY_KEY = "light_memory"
LIGHT_TICK_KEY = "light_tick"
LIGHT_TAG = "status"
# The tag of a push about Today (chat_notify.HOME_TAG, the bot's Today
# push): the app in view with Today showing has seen it.
HOME_TAG = "home"
LIGHT_TICK_S = 30.0
# The notices and reports kept: two weeks once read (the history's span,
# status_light.HISTORY_KEEP_S), and past LIGHT_NOTICES_KEEP the oldest read
# ones go (more than the history's entries, so each keeps its text).
LIGHT_NOTICES_KEEP = 240
LIGHT_NOTICE_READ_KEEP_S = 14 * 86400
LIGHT_OPENED_KEY = "light_opened"
LIGHT_DETAILS_REFUSED = f"Details show only in {_names.product()} on your own network."
# Home (docs/webchat.md, Home): the meta keys the host keeps its records
# under (`home:<name>`: the check-ins, the greeting, the briefing text the
# briefing lane handed over), the key of its tick's mark, and how often the
# tick runs.
HOME_KEY_PREFIX = "home:"
# A file whose id starts so (a commute's text for the Claude app) is served
# only to a request that may act on a card (WebHandler._file).
OWNER_FILE_PREFIX = "owner-"
HOME_TICK_KEY = "home_tick"
# The meta key of the store's own default for Where you answer
# (WebStore.cards_default), written once when the store first opens.
CARDS_DEFAULT_KEY = "cards_default"
HOME_TICK_S = 60.0
# How often Home is asked, between two ticks, if its sources moved
# (`home.moved()`, cheap): a yes runs the tick now.
HOME_LOOK_S = 2.0
# The longest ref of a Home item (`request:<id>`, `reply:<ledger id>`,
# `item:<conversation id>`).
HOME_REF_MAX = 400
HOME_ACT_FAILED = f"{_names.assistant()} could not do that. Try again in a minute."
LOOPBACK = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})
# Host names a loopback client (the relay client, a test) puts in Host and
# Origin, with this server's port.
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
_CHUNK_SIZE_RE = re.compile(rb"[0-9A-Fa-f]{1,8}")
_LENGTH_RE = re.compile(r"[0-9]{1,12}")
# A Markdown link in the bot's text (WebFrontend._local_links).
_MD_LINK_RE = re.compile(r"\[([^\]\n]{1,200})\]\((\S+?)\)")

# The web app's pages load only their own files: nothing inline, nothing
# from another origin.
HTML_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            "form-action 'none'")
# A stored file opened directly runs nothing.
FILE_CSP = "sandbox; default-src 'none'"
# The headers every answer carries; with the pages' policy, the app's page's
# security headers, which the signed bundle names too (headers.json).
COMMON_HEADERS = (("X-Content-Type-Options", "nosniff"),
                  ("Referrer-Policy", "same-origin"),
                  # No page of another origin (a deck on another port of the
                  # host) may load an answer of this one.
                  ("Cross-Origin-Resource-Policy", "same-origin"))
# A relay's origin as the page's connect-src names it: a scheme and a host,
# nothing a policy could read as another directive.
_ORIGIN_RE = re.compile(r"^https?://(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(:\d{1,5})?$")
# A relay URL's path as connect-src may carry it: plain segments only.
_RELAY_PATH_RE = re.compile(r"^(/(?!\.+(?:/|$))[A-Za-z0-9._~-]+)*$")
_DEVICE_RE = re.compile(r"^[0-9a-f]{16}$")
_BUNDLE_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
# The relay client's mark on a relayed owner route: the device id it read
# from the session (relay_client.OWNER_DEVICE_HEADER).
OWNER_DEVICE_HEADER = "X-Tacitus-Relay-Device"
# The owner routes a relayed request may reach, from an approved phone
# paired on the bot's own origin (relay_client.RELAYED_OWNER_ROUTES).
RELAYED_OWNER_ROUTES = frozenset({("POST", ("relay", "handoff")), ("GET", ("relay", "devices")),
                                  ("POST", ("relay", "approve")), ("POST", ("relay", "revoke"))})

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
    ".woff2": "font/woff2",
}


def _written_type(rel: str) -> str:
    """The type a file the bot writes is served with, by its extension."""
    return STATIC_TYPES.get(Path(rel).suffix.lower(), STATIC_TYPES[".json"])


PLACEHOLDER_PAGE = (b"<!doctype html><html><head><meta charset=\"utf-8\">"
                    b"<meta name=\"viewport\" content=\"width=device-width\">"
                    b"<title>Tacitus</title></head><body><p>The Tacitus web app is not "
                    b"installed in this tree (botcore/botcore/chat/webui/). The API answers "
                    b"under api/.</p></body></html>")

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels(
    id TEXT PRIMARY KEY, name TEXT, kind TEXT, archived INT DEFAULT 0,
    description TEXT DEFAULT '', muted INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages(
    seq INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT, id TEXT, thread_key TEXT,
    author TEXT, kind TEXT, text TEXT, card TEXT, file TEXT, reactions TEXT,
    posted_at REAL, updated_at REAL, history INT DEFAULT 0, edits TEXT, deleted_at REAL,
    owner_reactions TEXT, UNIQUE(channel, id));
CREATE INDEX IF NOT EXISTS messages_thread ON messages(channel, thread_key, seq);
CREATE INDEX IF NOT EXISTS messages_author ON messages(channel, author, seq);
CREATE TABLE IF NOT EXISTS events(
    seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, type TEXT, channel TEXT, id TEXT,
    payload TEXT);
CREATE TABLE IF NOT EXISTS files(
    id TEXT PRIMARY KEY, channel TEXT, name TEXT, path TEXT, mimetype TEXT, size INT,
    at REAL);
CREATE TABLE IF NOT EXISTS reads(channel TEXT PRIMARY KEY, seq INT);
CREATE TABLE IF NOT EXISTS thread_reads(
    channel TEXT, thread_key TEXT, seq INT, PRIMARY KEY (channel, thread_key));
CREATE TABLE IF NOT EXISTS push_subscriptions(
    endpoint TEXT PRIMARY KEY, keys TEXT, created_at REAL, last_ok REAL,
    failures INT DEFAULT 0, last_seen REAL, device TEXT);
CREATE TABLE IF NOT EXISTS push_queue(
    tag TEXT PRIMARY KEY, due_at REAL, payload TEXT, urgency TEXT, created_at REAL,
    channel TEXT, seq INTEGER);
CREATE TABLE IF NOT EXISTS push_sent(key TEXT PRIMARY KEY, at REAL);
CREATE TABLE IF NOT EXISTS push_shown(
    id INTEGER PRIMARY KEY AUTOINCREMENT, endpoint TEXT, tag TEXT, title TEXT, body TEXT,
    url TEXT, at REAL, done_at REAL);
CREATE TABLE IF NOT EXISTS push_clears(endpoint TEXT, at REAL);
CREATE TABLE IF NOT EXISTS push_unclosed(
    endpoint TEXT, tag TEXT, at REAL, PRIMARY KEY(endpoint, tag));
CREATE TRIGGER IF NOT EXISTS push_unclosed_gone AFTER DELETE ON push_subscriptions
BEGIN DELETE FROM push_unclosed WHERE endpoint = OLD.endpoint; END;
CREATE TABLE IF NOT EXISTS push_alert(tag TEXT PRIMARY KEY, fp TEXT, at REAL);
CREATE TABLE IF NOT EXISTS scheduled_posts(
    id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT, text TEXT, due_at REAL,
    created_at REAL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS thread_state(
    channel TEXT, thread_key TEXT, state TEXT, by TEXT, reason TEXT, at REAL,
    judged_seq INTEGER, stale INT DEFAULT 0, PRIMARY KEY (channel, thread_key));
CREATE TABLE IF NOT EXISTS thread_origin(
    channel TEXT, thread_key TEXT, origin TEXT, at REAL, PRIMARY KEY (channel, thread_key));
CREATE TABLE IF NOT EXISTS card_link(
    channel TEXT, thread_key TEXT, card_channel TEXT, card_id TEXT, at REAL,
    PRIMARY KEY (channel, thread_key, card_channel, card_id));
CREATE INDEX IF NOT EXISTS card_link_card ON card_link(card_id);
CREATE INDEX IF NOT EXISTS messages_id ON messages(id);
CREATE INDEX IF NOT EXISTS messages_kind ON messages(kind, posted_at);
CREATE INDEX IF NOT EXISTS messages_posted ON messages(posted_at);
CREATE TABLE IF NOT EXISTS message_tags(
    channel TEXT, id TEXT, tag TEXT, PRIMARY KEY (channel, id));
CREATE TABLE IF NOT EXISTS nudges(
    channel TEXT, thread_key TEXT, msg_id TEXT, at REAL, PRIMARY KEY (channel, thread_key));
CREATE TABLE IF NOT EXISTS light_notices(
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, text TEXT, at REAL, read_at REAL);
CREATE TABLE IF NOT EXISTS pair_codes(hash TEXT PRIMARY KEY, expires REAL, used REAL);
CREATE TABLE IF NOT EXISTS pair_devices(
    id TEXT PRIMARY KEY, hash TEXT, created REAL, seen REAL, label TEXT, via TEXT,
    parent TEXT, token TEXT);
"""


def _picked_day(text: str, spec: dict) -> str:
    """The day a date action's press sends (CardAction.date): YYYY-MM-DD
    within the action's min and max, else a 400 that names the range, so
    no press reaches the bot without a day in it."""
    lo, hi = str((spec or {}).get("min") or ""), str((spec or {}).get("max") or "")
    t = (text or "").strip()
    ok = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", t))
    if ok:
        try:
            datetime.strptime(t, "%Y-%m-%d")
        except ValueError:
            ok = False
    if not ok or (lo and t < lo) or (hi and t > hi):
        raise _HttpError(400, f"Pick a day from {_day_words(lo)} to {_day_words(hi, lo)}."
                         if lo and hi else "Pick a day.")
    return t


def _day_words(iso: str, since: str = "") -> str:
    """"Tue Nov 24"; with the year when it is not the year of `since`
    ("Tue Nov 23, 2027")."""
    try:
        d = datetime.strptime(iso, "%Y-%m-%d")
    except ValueError:
        return iso
    year = f", {d.year}" if since[:4] and since[:4] != iso[:4] else ""
    return f"{d:%a %b} {d.day}{year}"


def _status_name(status: Status | str) -> str:
    return status.value if isinstance(status, Status) else str(status)


# A bot reply's details (docs/webchat.md, Agent and model details): the line the chat
# bot appends to a reply ("---", then "_Tacitus · opus: 11s · 10% session ..._",
# maybe a rate-limit warning under it: claude_usage.format_usage_footer), and
# the scheduler's tool trace ("─────", then one ":calendar: ..." line per
# call: ea-chat-bot's _format_scheduler_trace), in either order at the end.
# The store holds the bot's _italics_ as *italics* (post's mrkdwn to
# markdown), so either mark ends a line. tests/test_web_frontend.py pins
# both to the functions that write them.
# The footer opens with the assistant's name; "EA" is the name stored replies
# carry from before the brand file named the assistant, so it always matches.
def _usage_tail(names: tuple[str, ...]) -> "re.Pattern[str]":
    opener = "|".join(re.escape(n) for n in names)
    return re.compile(r"(?:\A|\n+)---\n[_*](?:" + opener + r")(?!\w)[^\n]*[_*](?:\n[_*]:warning:[^\n]*[_*])*\s*\Z")


_USAGE_TAIL = _usage_tail(("EA",))


def set_footer_names(*names: str) -> None:
    """Fold the footers that open with these names (the bot's assistant
    name) as well as the old "EA" ones."""
    global _USAGE_TAIL
    given = [n.strip() for n in names if isinstance(n, str) and n.strip()]
    _USAGE_TAIL = _usage_tail(tuple(dict.fromkeys(given + ["EA"])))
_TRACE_TAIL = re.compile(r"(?:\A|\n+)\u2500{3,}\n(?::calendar:[^\n]*(?:\n|\Z))+\s*\Z")


def details_at(text: str) -> int | None:
    """Where a bot reply's details begin, in UTF-16 code units (the app's
    string index), or None when the reply has none. 0 means the message is
    details alone (a trace posted on its own)."""
    end = len(text or "")
    while True:
        m = _TRACE_TAIL.search(text, 0, end) or _USAGE_TAIL.search(text, 0, end)
        if m is None or m.start() >= end:
            break
        end = m.start()
    if end == len(text or ""):
        return None
    return len(text[:end].encode("utf-16-le")) // 2


def _new_room_color() -> str:
    return random.choice(ROOM_COLORS[:24])


def _loads(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


# The tag the posts made inside tagging() carry (this thread's), so a block
# in Action requests shows only its own lines (WebStore.requests).
_POST_TAG = threading.local()


@contextlib.contextmanager
def tagging(tag: str):
    """Every message this thread stores inside it carries `tag` (the
    `message_tags` table): the host names what a post belongs to (a Replies
    row: "reply:<row id>") with no match on its text."""
    before = getattr(_POST_TAG, "tag", "")
    _POST_TAG.tag = str(tag or "")[:120]
    try:
        yield
    finally:
        _POST_TAG.tag = before


# What this thread's posts push (quietly, one_push): `quiet` holds every
# push; `batch`, a list, takes the cards' pushes for one push at its end.
_PUSH_HOLD = threading.local()


@contextlib.contextmanager
def quietly():
    """The posts and cards this thread stores inside it push nothing: a
    line that repeats what the owner pressed a moment ago."""
    before = getattr(_PUSH_HOLD, "quiet", False)
    _PUSH_HOLD.quiet = True
    try:
        yield
    finally:
        _PUSH_HOLD.quiet = before


# The places where the owner talks with Tacitus; Action requests (`dm`)
# takes button presses only, and the digests take nothing.
TALK_KINDS = frozenset({"main", "sched", "room"})


def is_conversation(kind: str, first_kind: str, first_author: str, first_text: str | None,
                    owner_in: bool) -> bool:
    """Whether a thread is a conversation the owner is having, the rule of
    Recent: a thread that opens with a card or a card's status line never
    is; in Action requests (`dm`) only a thread the owner opened by typing
    there (before the place took button presses only) is one; in a talk
    place (TALK_KINDS) a thread the owner wrote in is one, and so is a
    briefing the bot opened in the EA channel (`main`: the morning briefing
    or an afternoon update, as the push policy reads its title). Anything
    else the bot opened (a briefing's slice in a project room, a notice, an
    alert, a pointer, a check) is not, until the owner writes in it."""
    if first_kind in ("card", "status"):
        return False
    if kind == "dm":
        return first_author == OWNER
    if kind not in TALK_KINDS:
        return False
    if owner_in:
        return True
    return kind == "main" and first_author == BOT and first_kind == "message" \
        and bool(web_push_policy.report_title(first_text))


def fts5_available(conn: sqlite3.Connection) -> bool:
    """Whether this connection's SQLite has the FTS5 full-text index: a
    table made and dropped in its temp schema."""
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.fts5_probe USING fts5(x)")
        conn.execute("DROP TABLE temp.fts5_probe")
    except sqlite3.Error:
        return False
    return True


def snippet(text: str | None, terms: list[str], width: int = SNIPPET_CHARS) -> str:
    """At most `width` characters of `text` on one line around the first
    place a search word starts a word (else the first place it appears),
    with an ellipsis where it is cut."""
    flat = " ".join((text or "").split())
    if len(flat) <= width:
        return flat
    at = -1
    for t in terms:
        m = re.search(r"(?<![^\W_])" + re.escape(t), flat, re.I) or re.search(re.escape(t), flat, re.I)
        if m and (at < 0 or m.start() < at):
            at = m.start()
    start = max(0, min(max(at, 0) - width // 3, len(flat) - width))
    out = flat[start:start + width]
    if start > 0:
        out = "…" + out[1:]
    if start + width < len(flat):
        out = out[:-1] + "…"
    return out


def _thread_title(text: str | None, card: str | None) -> str:
    """A conversation's name for a search hit: its first message's card
    title, else that message's first line; at most 120 characters."""
    c = _loads(card)
    title = str(c.get("title") or "").strip() if isinstance(c, dict) else ""
    if not title:
        title = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    return title[:120]


def sched_enabled(cfg: dict | None) -> bool:
    """True unless the web block turns the scheduling channel off
    (`"sched"` false, or "false", "0", "no" or "off");
    ea_config.web_sched_on reads the block by the same rule."""
    val = (cfg or {}).get("sched", True)
    return val is not False and str(val).strip().lower() not in ("false", "0", "no", "off")


def _norm_base(base: Any) -> str:
    """'/chat' for 'chat', '/chat/' or '/chat'; '' for the root."""
    b = "/" + str(base if base is not None else DEFAULT_BASE).strip().strip("/")
    return "" if b == "/" else b


def safe_name(name: str, default: str = "file") -> str:
    """A display name for a file: its last path part, control characters
    dropped, at most 200 characters."""
    base = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(ch for ch in base if ch >= " " and ch != "\x7f").strip()
    return base[:200] or default


def _disk_name(name: str) -> str:
    """A file name safe on any file system, for a download's target."""
    n = re.sub(r"[^A-Za-z0-9._-]+", "_", name or "").lstrip(".")
    return n[:120] or "file"


def _code_hash(code: str) -> str:
    """The kept form of a one-time pairing code."""
    return hashlib.sha256(("pair-code:" + str(code)).encode("utf-8")).hexdigest()


def _clock(at: float) -> str:
    """A time of day on this computer's clock, with the day, for a notice."""
    return time.strftime("%H:%M on %d %B", time.localtime(at)).replace(" 0", " ")


def _device_hash(secret: str) -> str:
    """The kept form of a paired browser's cookie secret."""
    return hashlib.sha256(("pair-device:" + str(secret)).encode("utf-8")).hexdigest()


class PairLimit(Exception):
    """Too many pairing codes were made; `wait_s` until the next may be."""

    def __init__(self, wait_s: float) -> None:
        super().__init__(f"too many pairing codes were made; make the next one in "
                         f"{max(1, round(wait_s / 60))} minute(s)")
        self.wait_s = float(wait_s)


# (a word in a User-Agent, the family's name); the first match wins.
_UA_BROWSERS = (("Edg", "Edge"), ("OPR", "Opera"), ("Firefox", "Firefox"), ("FxiOS", "Firefox"),
                ("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Safari", "Safari"))
_UA_SYSTEMS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
               ("Macintosh", "Mac"), ("Windows", "Windows"), ("CrOS", "Chromebook"),
               ("Linux", "Linux"))


def ua_label(user_agent: str) -> str:
    """A paired browser's label: the browser family and the system family
    its User-Agent names ("Safari on iPhone"), never the header itself."""
    ua = str(user_agent or "")[:512]
    browser = next((name for word, name in _UA_BROWSERS if word in ua), "A browser")
    system = next((name for word, name in _UA_SYSTEMS if word in ua), "")
    return f"{browser} on {system}" if system else browser


def _add_column(conn: sqlite3.Connection, table: str, column: str) -> None:
    """Add `column` (its name, then its type) to `table`. Another process
    that opened the store in the same moment may have added it since this
    one looked: that is the column wanted, not an error."""
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e).lower():
            raise


def _write_private(path: Path, data: bytes) -> None:
    """Write data at path, mode 0600, through a temp file and a rename."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# who is on the other end of a loopback connection (Linux; macOS in mac_peer)

PROC_NET = (Path("/proc/net/tcp"), Path("/proc/net/tcp6"))
# A Mac: the client socket and Tailscale's daemon come from mac_peer.
DARWIN = mac_peer.DARWIN
# The 401 body's hint when the owner's Tailscale login arrives on a host
# that is neither Linux nor macOS, where the header can never be trusted.
HEADER_OFF_HINT = ("the Tailscale sign-in header is trusted on Linux and macOS only; "
                   "on this host pair this browser once with the pairing token")
# The hint on a Mac, where only a Tailscale daemon that runs as root can
# open a trusted connection (mac_peer).
MAC_HINT = ("on a Mac the Tailscale sign-in header is trusted only from Tailscale running as "
            "root (the standalone app, or tailscaled started with sudo); with the App Store "
            "app pair this browser once with the pairing token")
TAILSCALED_SOCKETS = tailnet_source.DAEMON_SOCKETS
# Seconds between two lookups of tailscaled's uid after a mismatch.
TAILSCALED_RECHECK_S = 5.0
# Each reason the login header was refused after the peer check, logged
# once per process.
_HEADER_REFUSALS_LOGGED: set[str] = set()
_TCP_TIME_WAIT, _TCP_LISTEN = "06", "0A"
_ts_lock = threading.Lock()
_ts_cache: dict[str, Any] = {"uid": None, "at": 0.0}


def _proc_hex(ip: str) -> list[tuple[int, str]]:
    """(index into PROC_NET, the address as /proc/net/tcp* prints it) for
    an IP: each 32-bit word in host byte order, as uppercase hex. An
    IPv4-mapped IPv6 address is looked up in both tables."""
    try:
        if ":" not in ip:
            packed = socket.inet_aton(ip)
            return [(0, "%08X" % struct.unpack("=I", packed)[0])]
        packed = socket.inet_pton(socket.AF_INET6, ip.split("%", 1)[0])
    except (OSError, ValueError):
        return []
    words = "".join("%08X" % struct.unpack("=I", packed[i:i + 4])[0] for i in range(0, 16, 4))
    out = [(1, words)]
    if packed[:12] == b"\x00" * 10 + b"\xff\xff":
        out.append((0, "%08X" % struct.unpack("=I", packed[12:])[0]))
    return out


def peer_uid(peer: tuple, local: tuple) -> int | None:
    """The uid owning the client socket of a TCP connection, from
    /proc/net/tcp and /proc/net/tcp6: the entry whose local end is `peer`
    and whose remote end is `local` (this server's end). None on a host
    with neither /proc nor the Mac's socket list (mac_peer.peer_uid),
    when no live entry matches, or when the matches disagree."""
    if DARWIN:
        return mac_peer.peer_uid(peer, local)
    try:
        pip, pport = str(peer[0]), int(peer[1])
        lip, lport = str(local[0]), int(local[1])
    except (IndexError, TypeError, ValueError):
        return None
    uids: set[int] = set()
    lhex = dict(_proc_hex(lip))
    for table, phex in _proc_hex(pip):
        want_local = f"{phex}:{pport:04X}"
        rhex = lhex.get(table)
        if rhex is None:
            continue
        want_remote = f"{rhex}:{lport:04X}"
        try:
            text = PROC_NET[table].read_text()
        except OSError:
            continue
        for line in text.splitlines()[1:]:
            f = line.split()
            if len(f) < 10 or f[1].upper() != want_local or f[2].upper() != want_remote:
                continue
            if f[3] in (_TCP_TIME_WAIT, _TCP_LISTEN) or f[9] == "0":
                continue
            try:
                uids.add(int(f[7]))
            except ValueError:
                continue
    return uids.pop() if len(uids) == 1 else None


def _proc_euid(pid: int | str) -> int | None:
    """The effective uid the kernel gives for a process; None when its
    /proc entry cannot be read."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("Uid:"):
                return int(line.split()[2])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _lookup_tailscaled_uid() -> int | None:
    """0 while the Tailscale daemon runs as root: the main pid systemd
    records for its unit (tailnet_source.daemon_main_pids), else, with no
    such unit, a process named tailscaled whose effective uid the kernel
    gives as 0. None otherwise: a process of another account named like the
    daemon never counts."""
    pids = tailnet_source.daemon_main_pids(refresh=True)
    if pids:
        return 0 if any(_proc_euid(p) == 0 for p in pids) else None
    try:
        entries = [e for e in os.listdir("/proc") if e.isdigit()]
    except OSError:
        entries = []
    for pid in entries:
        try:
            if Path(f"/proc/{pid}/comm").read_text().strip() != "tailscaled":
                continue
        except OSError:
            continue
        if _proc_euid(pid) == 0:
            return 0
    return None


def tailscaled_uid(refresh: bool = False) -> int | None:
    """tailscaled's uid, looked up once and kept; `refresh` looks again
    (at most once in TAILSCALED_RECHECK_S), for a mismatch that a restarted
    daemon may explain. None when it cannot be found."""
    now = time.monotonic()
    with _ts_lock:
        have = _ts_cache["at"] > 0
        if have and not refresh:
            return _ts_cache["uid"]
        if have and now - _ts_cache["at"] < TAILSCALED_RECHECK_S:
            return _ts_cache["uid"]
        _ts_cache["uid"] = _lookup_tailscaled_uid()
        _ts_cache["at"] = now
        return _ts_cache["uid"]


def header_off_hint() -> str:
    """The 401 body's hint when the owner's login came on a connection the
    peer check refused: none on Linux, where the check ran and said no;
    MAC_HINT on a Mac; HEADER_OFF_HINT on any other host, where no check
    can run."""
    if any(p.exists() for p in PROC_NET):
        return ""
    return MAC_HINT if DARWIN else HEADER_OFF_HINT


def connection_up(conn: socket.socket) -> bool:
    """True while this server's end of a connection is still connected:
    the kernel then holds the address pair for it, so the client socket a
    peer lookup just found is this connection's. A client that resets its
    connection frees the pair for another socket, and its server end then
    answers getpeername with an error."""
    try:
        conn.getpeername()
    except OSError:
        return False
    return True


def peer_is_tailscaled(peer: tuple, local: tuple) -> bool:
    """True when the client end of a loopback TCP connection belongs to
    tailscaled's uid (Linux): only then is the identity header the
    proxy's. A mismatch looks tailscaled up again (rate-limited). On a Mac
    the socket must be root's and last used by Tailscale's daemon running
    as root, read at each request (mac_peer.opened_by_tailscale)."""
    if DARWIN:
        return mac_peer.opened_by_tailscale(peer, local)
    uid = peer_uid(peer, local)
    if uid is None:
        return False
    if uid == tailscaled_uid():
        return True
    return uid == tailscaled_uid(refresh=True)


# What a review page says to do when the header does not count.
REVIEW_PAIR = "open the page from another device of your tailnet once one of the two steps is done"


def default_header_refusal(resident_user: str = "", grace_until: float | None = None,
                           pair: str = REVIEW_PAIR) -> Callable[..., str]:
    """tailnet_source.refusal for a server behind tailscale serve that has
    no settings of its own (loopback TCP only): the daemon read now, and
    whether `resident_user` can use tailscaled's local API; while the web
    chat's TCP grace runs (`grace_until`), as during the chat's."""
    def judge(forwarded: list[str], transport: str = "tcp") -> str:
        facts = tailnet_source.node_facts()
        grace = grace_until is not None and time.time() < grace_until
        blocked = transport == "tcp" and (grace or bool(tailnet_source.resident_blocked(resident_user)))
        return tailnet_source.refusal(forwarded, facts, transport=transport, blocked=blocked,
                                      pair=pair)
    return judge


def grace_until_of(store_path: str | Path) -> float | None:
    """When the web chat's TCP grace ends, from its store's meta (read-only;
    it takes no write lock); None for none or no store."""
    path = Path(store_path)
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (TCP_GRACE_KEY,)).fetchone()
        finally:
            conn.close()
        return float(row[0]) + TCP_GRACE_S if row else None
    except (sqlite3.Error, TypeError, ValueError):
        return None


def login_refusal(conn: Any, client_address: Any, headers: Any, login: str, *,
                  peer_check: Callable[[tuple, tuple], bool] | None = None,
                  header_refusal: Callable[..., str] | None = None) -> tuple[bool, str] | None:
    """Whether the Tailscale login header on one request counts, for every
    server behind tailscale serve (the web chat, the review pages): None
    when the request names no such login (nothing to judge); (True, "")
    when it counts; else (False, the hint, "" for none).

    The connection must be the daemon's, still up after the lookup: on the
    Unix socket (client_address UNIX_PEER) a root Tailscale daemon process
    named by the kernel (tailnet_source.unix_peer, is_daemon); on loopback
    TCP a client socket of tailscaled's uid (`peer_check`, by default
    peer_is_tailscaled). Then `header_refusal(forwarded, transport=...)`
    (by default default_header_refusal()) judges the request itself."""
    got = headers.get("Tailscale-User-Login") or ""
    if not login or not got or not hmac.compare_digest(got.encode("utf-8"), login.encode("utf-8")):
        return None
    judge = header_refusal or default_header_refusal()
    forwarded = headers.get_all("X-Forwarded-For") or []
    if client_address == UNIX_PEER:
        if not daemon_on_socket(conn, client_address):
            return False, ""
        why = judge(forwarded, transport="unix")
        return not why, why
    if not client_address or client_address[0] not in LOOPBACK:
        return False, ""
    try:
        local = conn.getsockname()
    except OSError:
        local = None
    # The up check follows the lookup: a client that resets its connection
    # after its request frees the address pair, and a tailscaled socket that
    # took the pair before the lookup would answer for it.
    if local is not None and (peer_check or peer_is_tailscaled)(client_address, local) \
            and connection_up(conn):
        why = judge(forwarded, transport="tcp")
        return not why, why
    # The owner's own login, refused by the peer check: off Linux the 401
    # says what to do (header_off_hint).
    return False, header_off_hint()


def effective_host(conn: Any, client_address: Any, headers: Any) -> str:
    """The host a request names, for every decision that reads it (the
    Host check, the redirect to the install's one address): the `Host`
    header, on every listener but one. On the Unix socket, on a connection
    the kernel says a root Tailscale daemon process opened
    (tailnet_source.unix_peer, is_daemon), tailscale serve sends `Host:
    localhost` and puts the name and port the browser asked for in
    `X-Forwarded-Host`, replacing any a client sent
    (tests/fixtures/tailscale_serve/proxied-request-headers.json). There
    the answer is that header when the request carries exactly one with
    one value, else "" (no host: refused). From any other peer and on
    every TCP listener `X-Forwarded-Host` is a client's own text and is
    never read."""
    if daemon_on_socket(conn, client_address):
        values = headers.get_all("X-Forwarded-Host") or []
        if len(values) != 1 or "," in values[0]:
            return ""
        return values[0].strip()
    return headers.get("Host") or ""


def daemon_on_socket(conn: Any, client_address: Any) -> bool:
    """True for a connection on the Unix socket whose other end the kernel
    names as a root Tailscale daemon process, still up after the lookup.
    The one peer check of the socket: the sign-in (login_refusal) and the
    host a request names (effective_host) both ask it."""
    if client_address != UNIX_PEER:
        return False
    cred = tailnet_source.unix_peer(conn)
    return cred is not None and tailnet_source.is_daemon(cred[0], cred[1]) \
        and connection_up(conn)


def socket_peer_note(conn: Any) -> str:
    """What the kernel says of the other end of a Unix socket connection
    that daemon_on_socket refused, for the log: its uid and that the
    daemon check said no, or that no peer was named. Never a header's text."""
    cred = tailnet_source.unix_peer(conn)
    if cred is None:
        return "the kernel named no peer process"
    if cred[1] != 0:
        return f"the peer process runs as uid {cred[1]}, not as root"
    return "the peer process runs as uid 0, and the check for the Tailscale daemon said no"


def serve_login_refusal(handler: Any, login: str, *, resident_user: str = "",
                        grace_until: float | None = None) -> tuple[bool, str]:
    """login_refusal's verdict for a request handler of another server
    behind tailscale serve (draft_review.py, voice_eval.py): (True, "")
    only when the header counts as it would for the web chat over TCP,
    with the chat's grace; else (False, the hint, "" for none)."""
    verdict = login_refusal(handler.connection, handler.client_address, handler.headers, login,
                            header_refusal=default_header_refusal(resident_user, grace_until))
    return verdict if verdict is not None else (False, "")


def serve_login_ok(handler: Any, login: str, *, resident_user: str = "",
                   grace_until: float | None = None) -> bool:
    """serve_login_refusal's yes or no."""
    return serve_login_refusal(handler, login, resident_user=resident_user,
                               grace_until=grace_until)[0]


# the owner checks on the store and the pairing token

def private_problem(path: Path, kind: str) -> str | None:
    """None when `path` is a `kind` ("dir" or "file") that this euid owns,
    not a symlink, with no permission for group or others (a file with one
    link); else what is wrong with it."""
    try:
        st = os.lstat(path)
    except OSError as e:
        return f"{path}: {e.strerror or e}"
    want = "0700" if kind == "dir" else "0600"
    if stat.S_ISLNK(st.st_mode):
        return f"{path} is a symlink"
    if not (stat.S_ISDIR(st.st_mode) if kind == "dir" else stat.S_ISREG(st.st_mode)):
        return f"{path} is not a {'directory' if kind == 'dir' else 'regular file'}"
    euid = os.geteuid() if hasattr(os, "geteuid") else None
    if euid is not None and st.st_uid != euid:
        return f"{path} is owned by uid {st.st_uid}, not by this process's uid {euid}"
    if st.st_mode & 0o077:
        return f"{path} has mode {oct(st.st_mode & 0o777)}; it must be {want}"
    if kind == "file" and st.st_nlink != 1:
        return f"{path} has {st.st_nlink} links"
    return None


def _guarded_dir_problem(path: Path) -> str | None:
    """None when directory `path` is this euid's and no other user can
    write it (so no one else can swap a file in it)."""
    try:
        st = os.lstat(path)
    except OSError as e:
        return f"{path}: {e.strerror or e}"
    euid = os.geteuid() if hasattr(os, "geteuid") else None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return f"{path} is not a directory"
    if euid is not None and st.st_uid != euid:
        return f"{path} is owned by uid {st.st_uid}, not by this process's uid {euid}"
    if st.st_mode & 0o022:
        return f"{path} is writable by group or others (mode {oct(st.st_mode & 0o777)})"
    return None


def _inside(path: Path, roots: tuple[Path, ...]) -> Path | None:
    """The first of `roots` that `path` resolves into, else None."""
    try:
        real = Path(os.path.realpath(path))
    except (OSError, ValueError):
        return None
    for root in roots:
        try:
            if real == Path(os.path.realpath(root)) or real.is_relative_to(
                    Path(os.path.realpath(root))):
                return Path(root)
        except (OSError, ValueError):
            continue
    return None


def _hostport(value: str) -> tuple[str, int | None] | None:
    """(host lowercased, port or None) of a Host header's value; None when
    it is not a bare host[:port]."""
    value = (value or "").strip()
    if not value or any(c in value for c in "/?#@\\ \t"):
        return None
    try:
        parts = urllib.parse.urlsplit("//" + value)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    return (host, port) if host else None


def _origin_key(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) of an origin or URL, the port defaulted by the
    scheme; None for anything that is not http or https."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme not in ("http", "https") or not host or parts.username is not None:
        return None
    return scheme, host, port if port is not None else (443 if scheme == "https" else 80)


def parse_multipart(content_type: str, body: bytes) -> dict[str, dict]:
    """The parts of a multipart/form-data body by field name:
    {name: {"filename": str | None, "type": str, "data": bytes}}; of two
    parts with one name, the last. Raises ValueError for a body that is
    not multipart."""
    return dict(multipart_parts(content_type, body))


def multipart_parts(content_type: str, body: bytes) -> list[tuple[str, dict]]:
    """Every part of a multipart/form-data body in order, as (field name,
    part) with the part as parse_multipart gives it, so a name that comes
    more than once (several `file` parts) keeps each. Raises ValueError for
    a body that is not multipart."""
    ct = Message()
    ct["content-type"] = content_type or ""
    if ct.get_content_maintype() != "multipart":
        raise ValueError("not a multipart body")
    boundary = ct.get_param("boundary")
    if not boundary or not isinstance(boundary, str):
        raise ValueError("no multipart boundary")
    delim = b"\r\n--" + boundary.encode("latin-1")
    out: list[tuple[str, dict]] = []
    for chunk in (b"\r\n" + body).split(delim)[1:]:
        if chunk.startswith(b"--"):
            break
        eol = chunk.find(b"\r\n")
        if eol < 0:
            continue
        head, sep, data = chunk[eol + 2:].partition(b"\r\n\r\n")
        if not sep:
            continue
        hdr = Message()
        for line in head.decode("utf-8", "replace").split("\r\n"):
            key, _, val = line.partition(":")
            if key.strip():
                hdr[key.strip()] = val.strip()
        name = hdr.get_param("name", header="content-disposition")
        if not name:
            continue
        name = collapse_rfc2231_value(name)
        out.append((str(name), {"filename": hdr.get_filename(),
                                "type": hdr.get_content_type() if hdr.get("content-type") else "",
                                "data": data}))
    return out


class _Sub:
    """One event stream's queue; `dropped` once it fell too far behind.
    `start` is the log's last seq when it subscribed: every later event
    reaches its queue."""

    def __init__(self) -> None:
        self.q: queue.Queue = queue.Queue(maxsize=STREAM_QUEUE)
        self.dropped = False
        self.start = 0


class WebStore:
    """The SQLite store and the event fan-out.

    One connection, shared by every thread under one lock. A write to a
    message or a channel and its event go in one transaction; the event
    then goes to every subscriber's queue while the lock is held, so each
    queue sees events in seq order. Other processes may write the same
    file: `deliver_new` hands their events on, and `_delivered` (the last
    seq handed on) keeps any event from going out twice."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.files_dir = self.path.parent / FILES_DIR
        # One list (WebFrontend.one_list): a callable the front end sets; while
        # it answers True, Action requests and its count leave out the cards
        # Home holds (action_requests.listed, HOME_KINDS).
        self.gated_only: Callable[[], bool] | None = None
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fresh = not self.path.exists()
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self._conn.row_factory = sqlite3.Row
        if fresh:
            os.chmod(self.path, 0o600)
        with self._lock:
            self._conn.executescript(SCHEMA)
            if fresh:
                # A store made by this code is a new install's: no TCP grace
                # (WebFrontend._mark_tcp_grace), whoever opened it first.
                with self._conn:
                    self._conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)",
                                       (TCP_GRACE_KEY, "none"))
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(messages)")}
            if "history" not in cols:
                # A store from before the history copy: its rows are live ones.
                _add_column(self._conn, "messages", "history INT DEFAULT 0")
            for col, typ in (("edits", "TEXT"), ("deleted_at", "REAL"), ("owner_reactions", "TEXT")):
                if col not in cols:
                    # A store from before the owner's edits, removals and reactions.
                    _add_column(self._conn, "messages", f"{col} {typ}")
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(channels)")}
            if "muted" not in cols:
                # A store from before the mute: the digests start muted, as a
                # new digest channel does (upsert_channel).
                _add_column(self._conn, "channels", "muted INT DEFAULT 0")
                self._conn.execute("UPDATE channels SET muted=1 WHERE kind='digest'")
            if "color" not in cols:
                # A store from before room colors: each room gets one at start (color_rooms).
                _add_column(self._conn, "channels", "color TEXT")
            if "pinned" not in cols:
                # A store from before pins: no room is pinned to the top bar.
                _add_column(self._conn, "channels", "pinned INT DEFAULT 0")
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(pair_codes)")}
            for col, typ in (("minted", "REAL"), ("mono_from", "REAL"), ("mono_until", "REAL"),
                             ("via", "TEXT"), ("by", "TEXT")):
                if col not in cols:
                    # A store from before these: a code without them is refused.
                    _add_column(self._conn, "pair_codes", f"{col} {typ}")
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(push_subscriptions)")}
            if "pair_device" not in cols:
                # A store from before: no subscription names a paired browser.
                _add_column(self._conn, "push_subscriptions", "pair_device TEXT")
            if "last_seen" not in cols:
                # A store from before: a subscription counts as posted when made.
                _add_column(self._conn, "push_subscriptions", "last_seen REAL")
            if "device" not in cols:
                # A store from before: no subscription names a relay device.
                _add_column(self._conn, "push_subscriptions", "device TEXT")
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(push_queue)")}
            if "seq" not in cols:
                # A store from before: no queued push names a message.
                _add_column(self._conn, "push_queue", "channel TEXT")
                _add_column(self._conn, "push_queue", "seq INTEGER")
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(thread_state)")}
            if "stale" not in cols:
                # A store from before the stale shelf: the next tick marks them.
                _add_column(self._conn, "thread_state", "stale INT DEFAULT 0")
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(push_shown)")}
            if "done_at" not in cols:
                # A store from before the record of each push: one row per
                # browser and tag, gone at its clear. Its rows are the clears
                # still owed; each push is a row of its own from now on.
                self._conn.execute("ALTER TABLE push_shown RENAME TO push_shown_owed")
                self._conn.execute("CREATE TABLE push_shown(id INTEGER PRIMARY KEY AUTOINCREMENT, endpoint TEXT, "
                                   "tag TEXT, title TEXT, body TEXT, url TEXT, at REAL, done_at REAL)")
                self._conn.execute("INSERT INTO push_shown(endpoint, tag, title, at) "
                                   "SELECT endpoint, tag, title, at FROM push_shown_owed")
                self._conn.execute("DROP TABLE push_shown_owed")
            self._conn.execute("CREATE INDEX IF NOT EXISTS push_shown_tag ON push_shown(tag, done_at)")
            if not self._conn.execute("SELECT 1 FROM meta WHERE key=?", (CARDS_DEFAULT_KEY,)).fetchone():
                # Where a conversation's card goes while the web block's `home`
                # names no place (Where you answer, cards_default): a store made
                # now is a new install's, whose cards come in the conversation;
                # a store from before keeps them gathered in the DM, On Home.
                self._conn.execute("INSERT INTO meta(key, value) VALUES (?, ?)",
                                   (CARDS_DEFAULT_KEY, "thread" if fresh else "dm"))
            self._conn.commit()
            # "fts5" or "like": how search() reads the messages in this process.
            self.search_mode = self._open_search()
        self.redirects = self._read_redirects()
        self._subs: list[_Sub] = []
        self._pending: list[tuple[int, str, str]] = []
        self._emitted = 0
        # The last event seq handed to the streams, or passed over while
        # none was open: a stream that opens later replays from the log.
        self._delivered = self.max_event_seq()
        # Called with each live message of the owner's once it is stored
        # (the web app's, or one the composite mirrors from the primary).
        self.on_owner: Callable[[dict], None] | None = None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # search: the FTS5 index when this SQLite has it, else LIKE

    def _open_search(self) -> str:
        """The search mode: "fts5" when this SQLite has FTS5, else "like".
        The `messages_fts` index holds one row per message (rowid = seq,
        the message's text), written by this class beside each change of a
        text (`_index`), never by a trigger, so a process whose SQLite lacks
        FTS5 still writes the store. An index whose row count differs from
        the messages' (a store from before it, or rows another process
        wrote without it) is built again. Caller holds the lock."""
        if not fts5_available(self._conn):
            return "like"
        try:
            with self._conn:
                self._conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING "
                                   "fts5(text, tokenize='unicode61 remove_diacritics 2')")
                n = self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                if self._conn.execute("SELECT COUNT(*) FROM messages_fts").fetchone()[0] != n:
                    self._conn.execute("DELETE FROM messages_fts")
                    self._conn.execute("INSERT INTO messages_fts(rowid, text) "
                                       "SELECT seq, COALESCE(text, '') FROM messages")
            return "fts5"
        except sqlite3.Error as e:
            log.warning("web chat: no search index (%s); search reads each message", e)
            return "like"

    def _index(self, seq: int, text: str | None) -> None:
        """Put a message's text in the search index (None takes it out),
        inside the caller's transaction. A failed write turns the index off
        in this process, and the message's own write goes on."""
        if self.search_mode != "fts5":
            return
        try:
            self._conn.execute("DELETE FROM messages_fts WHERE rowid=?", (seq,))
            if text is not None:
                self._conn.execute("INSERT INTO messages_fts(rowid, text) VALUES (?, ?)", (seq, text))
        except sqlite3.Error as e:
            log.warning("web chat: the search index failed (%s); search reads each message", e)
            self.search_mode = "like"

    def search(self, query: str, channel: str | None = None, limit: int = 50) -> list[dict]:
        """The messages whose text holds every word of `query`, newest
        first, at most `limit`, a removed one left out; each {"channel",
        "channel_name", "thread_key", "thread_title", "id", "author", "kind",
        "posted_at", "snippet"}. With the index a word is letters and digits
        and matches the start of a word, in any case and with or without
        accents; without it a word is what lies between spaces and matches
        anywhere in the text, in any ASCII case."""
        sql = ("SELECT m.channel, m.thread_key, m.id, m.author, m.kind, m.text, m.posted_at, "
               "c.name AS channel_name, p.text AS p_text, p.card AS p_card FROM {src} "
               "LEFT JOIN channels c ON c.id = m.channel LEFT JOIN messages p ON p.seq = "
               "(SELECT MIN(seq) FROM messages WHERE channel = m.channel AND thread_key = m.thread_key) "
               "WHERE m.deleted_at IS NULL AND (? IS NULL OR m.channel = ?) AND {match} "
               "ORDER BY m.posted_at DESC, m.seq DESC LIMIT ?")
        if self.search_mode == "fts5":
            terms = _TERM_RE.findall(query)
            words = " ".join('"' + t.replace('"', '""') + '"*' for t in terms)
            sql = sql.format(src="messages_fts JOIN messages m ON m.seq = messages_fts.rowid",
                             match="messages_fts MATCH ?")
            args: tuple = (channel, channel, words, int(limit))
        else:
            terms = query.split()
            esc = [t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for t in terms]
            sql = sql.format(src="messages m",
                             match=" AND ".join(["m.text LIKE ? ESCAPE '\\'"] * len(terms)))
            args = (channel, channel, *(f"%{t}%" for t in esc), int(limit))
        if not terms:
            return []
        return [{"channel": r["channel"], "channel_name": r["channel_name"] or r["channel"],
                 "thread_key": r["thread_key"], "thread_title": _thread_title(r["p_text"], r["p_card"]),
                 "id": r["id"], "author": r["author"], "kind": r["kind"],
                 "posted_at": r["posted_at"], "snippet": snippet(r["text"], terms)}
                for r in self._all(sql, args)]

    def thread_titles(self) -> list[dict]:
        """Every conversation by its name, for Find or ask: {"channel",
        "channel_name", "thread_key", "title", "at"} (its first message's
        card title or first line, and when its newest message came), the
        digest channel's left out, a conversation whose first message was
        removed or has no words too."""
        rows = self._all(
            "SELECT t.channel AS channel, t.k AS k, t.last_at AS last_at, f.text AS text, f.card AS card, "
            "c.name AS name FROM (SELECT channel, thread_key AS k, MIN(seq) AS first, MAX(posted_at) AS last_at "
            "FROM messages GROUP BY channel, thread_key) t JOIN channels c ON c.id = t.channel AND "
            "c.kind != 'digest' JOIN messages f ON f.seq = t.first WHERE f.deleted_at IS NULL")
        out = []
        for r in rows:
            title = _thread_title(r["text"], r["card"])
            if title:
                out.append({"channel": r["channel"], "channel_name": r["name"] or r["channel"],
                            "thread_key": r["k"], "title": title, "at": r["last_at"] or 0})
        return out

    # reads

    def any_message(self) -> bool:
        """True when the store holds a message: an install that has run."""
        return self._one("SELECT 1 AS x FROM messages LIMIT 1") is not None

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, args).fetchone()

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def ok(self) -> bool:
        try:
            return self._one("SELECT 1") is not None
        except sqlite3.Error:
            return False

    def _read_redirects(self) -> dict[str, str]:
        """The map of old channel ids to new ones (REDIRECTS_KEY); empty
        when there is none or it is not a map of strings."""
        row = self._one("SELECT value FROM meta WHERE key=?", (REDIRECTS_KEY,))
        try:
            data = json.loads(row["value"]) if row else {}
        except (TypeError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}

    def canonical(self, cid: str) -> str:
        """The id a channel id names now: a channel's id in history imported
        from Zulip gives its new id (`redirects`); any other id is itself."""
        return self.redirects.get(cid, cid) if cid else cid

    def channel(self, cid: str) -> dict | None:
        row = self._one("SELECT * FROM channels WHERE id=?", (cid,))
        return self._channel_json(row) if row else None

    def _channel_json(self, row: sqlite3.Row) -> dict:
        cid = row["id"]
        last = self._one("SELECT MAX(posted_at) AS t FROM messages WHERE channel=?", (cid,))
        out = {"id": cid, "name": row["name"] or "", "kind": row["kind"] or "room",
               "archived": bool(row["archived"]), "description": row["description"] or "",
               "muted": bool(row["muted"]), "color": row["color"] or "", "pinned": bool(row["pinned"]),
               "last_at": last["t"] if last else None, **self._counts(cid)}
        if out["kind"] == "dm":
            out["waiting"] = sum(self.waiting_cards(cid).values()) + self.waiting_elsewhere(cid)
        return out

    def cards_default(self) -> str:
        """Where a conversation's card goes while the web block's `home`
        names no place: "thread" for a store made after the choice existed
        (a new install: in the conversation), "dm" for one from before (its
        cards stay gathered in the DM, each an item on Home: On Home)."""
        row = self._one("SELECT value FROM meta WHERE key=?", (CARDS_DEFAULT_KEY,))
        return "thread" if row and row["value"] == "thread" else "dm"

    def one_list(self) -> bool:
        """The front end's one-list switch, False without one or when it fails."""
        try:
            return bool(self.gated_only and self.gated_only())
        except Exception:
            return False

    def waiting_cards(self, channel: str) -> dict[str, int]:
        """{thread key: how many cards there wait for a tap} (_live_cards)."""
        out: dict[str, int] = {}
        for r in self._live_cards(channel):
            out[r["thread_key"]] = out.get(r["thread_key"], 0) + 1
        return out

    def _live_cards(self, channel: str) -> list[sqlite3.Row]:
        """The channel's cards that wait for a tap, oldest first: a card
        whose buttons still act (thread_state._live: no outcome yet, an
        action or a select, no undo mark, younger than the card registry
        keeps it). With one list on, a card of a kind Home holds waits
        there, not here (action_requests.on_home)."""
        return self._live_of(self._all("SELECT * FROM messages WHERE channel=? AND kind='card' AND "
                                       "deleted_at IS NULL AND posted_at > ? ORDER BY seq",
                                       (channel, time.time() - _ts.CARD_LIVE_S)))

    def _live_of(self, rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
        """Of the card rows, the ones that wait for a tap (_live_cards)."""
        now, gated = time.time(), self.one_list()
        out = []
        for r in rows:
            card = _loads(r["card"])
            if _ts.is_live_card({"kind": r["kind"], "card": card, "posted_at": r["posted_at"]}, now) \
                    and not (gated and _requests.on_home(card)):
                out.append(r)
        return out

    def _counts(self, channel: str) -> dict:
        """The channel's read state as its row and the `read` event carry
        it: `unread_threads` (each thread with unread messages: how many),
        `unread` (their sum) and `as_of`, the seq of the last event they
        take in. They are read in one transaction, so they take in every
        event up to as_of and none after it: an app that holds them counts
        each later message itself, and keeps them over an older answer."""
        def read() -> dict:
            threads = {r["k"]: int(r["n"]) for r in self._unread_rows(channel)}
            return {"as_of": self.max_event_seq(), "unread": sum(threads.values()),
                    "unread_threads": threads}
        return self._snapshot(read)

    def _snapshot(self, read: Callable[[], Any]) -> Any:
        """`read()` in one read transaction: what it reads takes in every
        event up to the last one it sees and none after it."""
        with self._lock:
            if self._conn.in_transaction:
                return read()
            self._conn.execute("BEGIN")
            try:
                return read()
            finally:
                self._conn.commit()

    def _unread_rows(self, channel: str) -> list[sqlite3.Row]:
        """Each thread of the channel with unread messages: {"k" (its key),
        "n" (how many), "first" (the oldest one's seq)}. An unread message
        is the bot's, live, and after the latest of the channel's floor
        (`reads`), the thread's read mark (`thread_reads`) and the owner's
        last live message in the thread. A history row (copied from the
        primary's past) counts neither as unread nor as the owner's last
        message. The bot's messages above the floor come from the
        `messages_author` index; the owner's last message is a walk back
        through its thread (`messages_thread`) to the first one."""
        row = self._one("SELECT seq FROM reads WHERE channel=?", (channel,))
        floor = int(row["seq"] or 0) if row else 0
        return self._all(
            "SELECT m.thread_key AS k, COUNT(*) AS n, MIN(m.seq) AS first FROM messages m "
            "WHERE m.channel=? AND m.author=? AND m.seq > ? AND m.history=0 "
            "AND m.seq > COALESCE((SELECT r.seq FROM thread_reads r WHERE r.channel=m.channel "
            "AND r.thread_key=m.thread_key), 0) "
            "AND m.seq > COALESCE((SELECT o.seq FROM messages o INDEXED BY messages_thread "
            "WHERE o.channel=m.channel AND o.thread_key=m.thread_key AND o.author=? "
            "AND o.history=0 ORDER BY o.seq DESC LIMIT 1), 0) "
            "GROUP BY m.thread_key", (channel, BOT, floor, OWNER))

    def channels(self) -> list[dict]:
        rows = self._all("SELECT * FROM channels ORDER BY CASE kind WHEN 'dm' THEN 0 "
                         "WHEN 'main' THEN 1 WHEN 'sched' THEN 2 ELSE 3 END, name, id")
        return [self._channel_json(r) for r in rows]

    def _row(self, channel: str, mid: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM messages WHERE channel=? AND id=?", (channel, mid))

    def message(self, channel: str, mid: str) -> dict | None:
        row = self._row(channel, mid)
        return self._msg_json(row) if row else None

    def locate(self, channel: str, mid: str) -> dict | None:
        """{"channel", "thread_key", "id"} of the message a link names: by
        channel and id, or by the id alone when the link names no channel
        (a link in history imported from Zulip, whose ids are unique) and
        one channel holds it."""
        if channel:
            rows = self._all("SELECT channel, thread_key, id FROM messages WHERE channel=? AND id=?",
                             (channel, mid))
        else:
            rows = self._all("SELECT channel, thread_key, id FROM messages WHERE id=? LIMIT 2", (mid,))
        return dict(rows[0]) if len(rows) == 1 else None

    def primary_links(self) -> list[dict]:
        """The bot's messages whose text links to the primary's messages (a
        Slack permalink): {"channel", "id", "text"}."""
        return [dict(r) for r in self._all(
            "SELECT channel, id, text FROM messages WHERE author=? AND deleted_at IS NULL "
            "AND text LIKE '%/archives/%'", (BOT,))]

    def _msg_json(self, row: sqlite3.Row, reply_count: int | None = None) -> dict:
        if reply_count is None:
            t = self._one("SELECT MIN(seq) AS first, COUNT(*) AS n FROM messages "
                          "WHERE channel=? AND thread_key=?", (row["channel"], row["thread_key"]))
            reply_count = int(t["n"]) - 1 if t and t["first"] == row["seq"] else 0
        return {"seq": row["seq"], "channel": row["channel"], "id": row["id"],
                "thread_key": row["thread_key"], "author": row["author"], "kind": row["kind"],
                "text": row["text"] or "", "card": _requests.lock(_loads(row["card"])),
                "file": _loads(row["file"]), "reactions": _loads(row["reactions"]) or [],
                "owner_reactions": _loads(row["owner_reactions"]) or [],
                "deleted": row["deleted_at"] is not None,
                "posted_at": row["posted_at"], "updated_at": row["updated_at"],
                "reply_count": max(0, reply_count),
                **self._details_json(row)}

    @staticmethod
    def _details_json(row: sqlite3.Row) -> dict:
        """`details_at` for a bot reply that ends in its details (details_at):
        the app leaves them out unless Settings shows them."""
        if row["author"] != BOT or row["kind"] != "message" or not row["text"]:
            return {}
        at = details_at(row["text"])
        return {} if at is None else {"details_at": at}

    def thread_of(self, channel: str, key: str | None) -> str | None:
        """The thread key `key` names in the channel: the key itself when a
        message carries it, the thread of the message whose id it is, else
        None."""
        if not key:
            return None
        if self._one("SELECT 1 FROM messages WHERE channel=? AND thread_key=? LIMIT 1",
                     (channel, key)):
            return key
        row = self._row(channel, key)
        return row["thread_key"] if row else None

    def thread_channel(self, key: str | None) -> str | None:
        """The one channel that holds thread `key` (or the message whose id
        it is); None when no channel or more than one does. A standalone
        key (`t<seq>`, `w<seq>`) is unique across the store."""
        if not key:
            return None
        for col in ("thread_key", "id"):
            rows = self._all(f"SELECT DISTINCT channel FROM messages WHERE {col}=? LIMIT 2",
                             (key,))
            if rows:
                return rows[0]["channel"] if len(rows) == 1 else None
        return None

    def thread(self, channel: str, key: str, limit: int = 1000, *,
               history: bool = False, newest: bool = False) -> list[dict]:
        """The thread's messages, oldest first: its first message, then the
        replies. With `history` each also says whether it is a history row
        (copied from the primary's past, without its reactions). With
        `newest` a thread longer than `limit` gives its first message and
        the newest `limit - 1`."""
        if newest:
            rows = self._all("SELECT * FROM (SELECT * FROM messages WHERE channel=? "
                             "AND thread_key=? ORDER BY seq DESC LIMIT ?) ORDER BY seq",
                             (channel, key, max(int(limit) - 1, 1)))
            first = self._all("SELECT * FROM messages WHERE channel=? AND thread_key=? "
                              "ORDER BY seq LIMIT 1", (channel, key))
            if first and rows and first[0]["seq"] != rows[0]["seq"]:
                rows = first + rows
        else:
            rows = self._all("SELECT * FROM messages WHERE channel=? AND thread_key=? "
                             "ORDER BY seq LIMIT ?", (channel, key, int(limit)))
        out = [self._msg_json(r) if i == 0 else self._msg_json(r, 0)
               for i, r in enumerate(rows)]
        if history:
            for j, r in zip(out, rows):
                j["history"] = bool(r["history"])
        return out

    def threads(self, channel: str, limit: int = 50, before: int | None = None) -> list[dict]:
        """Each thread's first message, newest first, with reply_count,
        last_at (its newest post) and its state (`state`, `state_by`,
        `state_reason`, `state_at`; "none" and nulls for a thread with no
        state row); `before` is a first message's seq, and a page holds the
        threads that opened before it. A conversation shows each thread as
        its first message with a reply line (docs/webchat.md, Threads), so
        a thread with replies carries `last` (its newest reply: author,
        kind, one line of it, when), and one with cards that wait for a tap
        carries them whole in `cards`, so nothing that needs the owner hides
        inside a thread."""
        rows = self._all(
            "SELECT m.*, t.n AS n, t.last_at AS last_at, s.state AS st_state, s.by AS st_by, "
            "s.reason AS st_reason, s.at AS st_at, s.stale AS st_stale FROM messages m "
            "JOIN (SELECT MIN(seq) AS first, COUNT(*) AS n, MAX(posted_at) AS last_at "
            "FROM messages WHERE channel=? GROUP BY thread_key) t "
            "ON m.seq = t.first LEFT JOIN thread_state s "
            "ON s.channel = m.channel AND s.thread_key = m.thread_key "
            "WHERE (? IS NULL OR m.seq < ?) "
            "ORDER BY m.seq DESC LIMIT ?", (channel, before, before, int(limit)))
        return self._lined([self._thread_json(r) for r in rows], self._live_cards(channel))

    def _lined(self, out: list[dict], live: list[sqlite3.Row]) -> list[dict]:
        """The thread rows, each with `waiting` (its cards in `live`, the
        cards that wait for a tap), `cards` (those cards whole) and `last`
        (its newest reply), as threads() gives them."""
        waiting: dict[tuple[str, str], int] = {}
        for r in live:
            waiting[(r["channel"], r["thread_key"])] = waiting.get((r["channel"], r["thread_key"]), 0) + 1
        keys: dict[str, list[str]] = {}
        for j in out:
            if j["reply_count"]:
                keys.setdefault(j["channel"], []).append(j["thread_key"])
        last = {(ch, k): v for ch, ks in keys.items() for k, v in self._last_replies(ch, ks).items()}
        for j in out:
            at = (j["channel"], j["thread_key"])
            j["waiting"] = waiting.get(at, 0)
            if at in last:
                j["last"] = last[at]
            if j["waiting"]:
                j["cards"] = [self._msg_json(r, 0) for r in live
                              if (r["channel"], r["thread_key"]) == at and r["seq"] != j["seq"]]
        return out

    def everything(self, limit: int = 50, before: int | None = None, *,
                   hidden: Iterable[str] = ()) -> dict:
        """Everything's list (docs/webchat.md, Everything) in one snapshot,
        {"threads", "active", "as_of"}: the threads of every conversation
        the owner has, each row as threads() gives it. It holds the EA
        channel and every room that is not archived (a muted one too: a
        mute quiets its counts, not its threads), and Scheduling's threads
        only where they wait on the owner (activity.waits_on_you: a needs_you
        state off the stale shelf, or a card that waits for a tap); never the DM (its cards are Home's items), the digests
        (To read on Home) or a channel in `hidden`. `threads` is a page in a
        channel's order, newest first message first, `limit` of them before
        the first message `before`; `active` (on the first page) Active now
        (_active). The page reads messages from the newest back and stops
        at `limit` first messages, so its time grows with the page, not with
        the store. It moves no read mark."""
        def read() -> dict:
            hide = set(hidden)
            places = {r["id"]: r["kind"] for r in self._all(
                "SELECT id, kind FROM channels WHERE archived = 0 AND kind IN ('main', 'room', 'sched')")
                if r["id"] not in hide}
            if not places:
                return {"threads": [], "active": [], "as_of": self.max_event_seq()}
            live = [r for r in self._live_of(self._all(
                "SELECT * FROM messages WHERE kind='card' AND deleted_at IS NULL AND posted_at > ? ORDER BY seq",
                (time.time() - _ts.CARD_LIVE_S,))) if r["channel"] in places]
            talks = [c for c, k in places.items() if k in EVERYTHING_KINDS]
            sched = [c for c, k in places.items() if k == "sched"]
            tapped = sorted({r["thread_key"] for r in live if r["channel"] in sched})
            marks = lambda xs: ",".join("?" * len(xs)) or "NULL"  # noqa: E731
            # `+m.channel` keeps the channel terms off the indexes: the plan
            # walks messages by seq, newest first, and stops at the limit.
            rows = self._all(
                "SELECT m.*, (SELECT COUNT(*) FROM messages x WHERE x.channel = m.channel AND "
                "x.thread_key = m.thread_key) AS n, (SELECT MAX(posted_at) FROM messages x WHERE "
                "x.channel = m.channel AND x.thread_key = m.thread_key) AS last_at, s.state AS st_state, "
                "s.by AS st_by, s.reason AS st_reason, s.at AS st_at, s.stale AS st_stale "
                "FROM messages m LEFT JOIN thread_state s ON s.channel = m.channel AND s.thread_key = m.thread_key "
                f"WHERE (+m.channel IN ({marks(talks)}) OR (+m.channel IN ({marks(sched)}) AND "
                f"(s.state = 'needs_you' AND s.stale = 0 OR m.thread_key IN ({marks(tapped)})))) AND m.seq < ? "
                "AND NOT EXISTS (SELECT 1 FROM messages o WHERE o.channel = m.channel AND "
                "o.thread_key = m.thread_key AND o.seq < m.seq) ORDER BY m.seq DESC LIMIT ?",
                (*talks, *sched, *tapped, (1 << 62) if before is None else int(before), int(limit)))
            page = self._lined([self._thread_json(r) for r in rows], live)
            return {"threads": page, "active": self._active(places, live) if before is None else [],
                    "as_of": self.max_event_seq()}
        return self._snapshot(read)

    def _active(self, places: dict[str, str], live: list[sqlite3.Row]) -> list[dict]:
        """Everything's Active now (everything): the threads in `places`
        that wait on the owner or are in motion, as activity.kind says (the
        one meaning: a card in `live` or a needs_you state off the shelf;
        a running turn, or the other side last and the thread not settled,
        for a thread begun before the last ACTIVE_S, which a channel's
        order leaves where it began). Scheduling's only where it waits.
        What waits first, then newest move first, ACTIVE_CAP at most, each
        a thread row."""
        now = time.time()
        moved: dict[tuple[str, str], float] = {}
        for r in self._all("SELECT channel, thread_key, MAX(posted_at) AS t FROM messages "
                           "WHERE posted_at > ? GROUP BY channel, thread_key", (now - _act.ACTIVE_S,)):
            if places.get(r["channel"]) in EVERYTHING_KINDS:
                moved[(r["channel"], r["thread_key"])] = r["t"] or 0.0
        for r in live:
            at = (r["channel"], r["thread_key"])
            moved[at] = max(moved.get(at, 0.0), r["posted_at"] or 0.0)
        for r in self._all("SELECT s.channel, s.thread_key, (SELECT MAX(posted_at) FROM messages x WHERE "
                           "x.channel = s.channel AND x.thread_key = s.thread_key) AS t FROM thread_state s "
                           "WHERE (s.state = 'needs_you' AND s.stale = 0) OR s.state = 'working'"):
            if r["channel"] in places and r["t"] is not None:
                moved.setdefault((r["channel"], r["thread_key"]), r["t"])
        rows = []
        for ch, key in moved:
            got = self._all(self._THREAD_ROW, (ch, key))
            if got:
                rows.append(self._thread_json(got[0]))
        picked = []
        for j in self._lined(rows, live):
            last, place = j.get("last") or {}, places.get(j["channel"])
            how = _act.kind(
                live_card=bool(j.get("waiting")), state=j.get("state"), stale=bool(j.get("stale")),
                replies=int(j.get("reply_count") or 0), last_author=last.get("author"),
                last_kind=last.get("kind"), last_outcome=last.get("outcome"),
                moved_at=float(j.get("last_at") or 0), began_at=float(j.get("posted_at") or 0), now=now)
            if how == _act.WAITS or (how == _act.MOTION and place in EVERYTHING_KINDS):
                picked.append((how != _act.WAITS, -max(float(last.get("at") or 0), float(j.get("last_at") or 0),
                                                       float(j.get("posted_at") or 0)), j))
        picked.sort(key=lambda x: x[:2])
        return [j for *_k, j in picked[:ACTIVE_CAP]]

    def _last_replies(self, channel: str, keys: list[str]) -> dict[str, dict]:
        """{thread key: its newest message, as the reply line shows it}: who
        wrote it, its kind, one line of it (a card's title, a file's name)
        and when."""
        out: dict[str, dict] = {}
        for i in range(0, len(keys), 200):
            part = keys[i:i + 200]
            marks = ",".join("?" * len(part))
            for r in self._all(
                    "SELECT m.* FROM messages m JOIN (SELECT thread_key, MAX(seq) AS s FROM messages "
                    f"WHERE channel=? AND thread_key IN ({marks}) GROUP BY thread_key) x ON m.seq = x.s",
                    (channel, *part)):
                card, file = _loads(r["card"]) or {}, _loads(r["file"]) or {}
                words = r["text"] or (card.get("title") if isinstance(card, dict) else "") or (
                    file.get("name") if isinstance(file, dict) else "") or ""
                out[r["thread_key"]] = {"author": r["author"], "kind": r["kind"], "at": r["posted_at"],
                                        "text": "" if r["deleted_at"] is not None else _ts.plain(words, 160),
                                        **({"outcome": _ts.outcome(r["text"])} if r["kind"] == "status" else {})}
        return out

    @staticmethod
    def _state_fields(r: sqlite3.Row) -> dict:
        state = r["st_state"] if r["st_state"] in _ts.STATES else None
        if state is None:
            return {"state": "none", "state_by": None, "state_reason": "", "state_at": None,
                    "stale": False, "tap": False, "aside": False}
        return {"state": state, "state_by": r["st_by"], "state_reason": r["st_reason"] or "",
                "state_at": r["st_at"], "stale": bool(r["st_stale"]),
                "tap": _ts.waits_on_tap(state, r["st_by"], r["st_reason"]),
                "aside": _ts.put_aside(state, r["st_by"], r["st_reason"])}

    # the state of a conversation (docs/webchat-state.md)

    def thread_state(self, channel: str, thread_key: str) -> dict | None:
        """The thread's state row ({"channel", "thread_key", "state", "by",
        "reason", "at", "judged_seq"}), or None."""
        row = self._one("SELECT * FROM thread_state WHERE channel=? AND thread_key=?",
                        (channel, thread_key))
        return dict(row) if row else None

    @staticmethod
    def _state_event(row: dict) -> dict:
        out = {k: row[k] for k in ("channel", "thread_key", "state", "by", "reason", "at")}
        out["stale"] = bool(row.get("stale"))
        out["tap"] = _ts.waits_on_tap(row["state"], row["by"], row["reason"])
        out["aside"] = _ts.put_aside(row["state"], row["by"], row["reason"])
        return out

    def _last_at(self, channel: str, thread_key: str) -> float | None:
        """The thread's newest message time, without the bot's nudges (the
        stale shelf's clock); None for a thread with no messages. Inside
        the caller's lock."""
        row = self._conn.execute(
            "SELECT MAX(m.posted_at) AS t FROM messages m WHERE m.channel=? AND m.thread_key=? "
            "AND NOT EXISTS (SELECT 1 FROM nudges n WHERE n.channel=m.channel AND "
            "n.thread_key=m.thread_key AND n.msg_id=m.id)", (channel, thread_key)).fetchone()
        return row["t"] if row else None

    def set_thread_state(self, channel: str, thread_key: str, state: str, by: str,
                         reason: str, *, judged_seq: int) -> dict:
        """Write the thread's state; the row as the `thread_state` event
        carries it. A change of the state, `by` or the reason sets `at` and
        appends the event; a write that changes only judged_seq is silent.
        A rule's or the model's write never goes back: it is dropped when
        the row was judged on a newer message, or when the owner set it on
        the same message or a newer one. `stale` follows the conversation
        (thread_state.is_stale): a new state on a conversation quiet past a
        week goes straight to the shelf, and a write that finds the mark
        out of date sets it, with the event."""
        if state not in _ts.STATES or by not in _ts.BY:
            raise ValueError(f"not a thread state: {state!r} by {by!r}")
        judged_seq = int(judged_seq)

        def run() -> dict:
            row = self._conn.execute("SELECT * FROM thread_state WHERE channel=? AND thread_key=?",
                                     (channel, thread_key)).fetchone()
            old = dict(row) if row else None
            if old is not None and by != "owner":
                seen = int(old["judged_seq"] or 0)
                if seen > judged_seq or (old["by"] == "owner" and seen >= judged_seq):
                    return self._state_event(old)
            now = time.time()
            last = self._last_at(channel, thread_key)
            if old is not None and (old["state"], old["by"], old["reason"]) == (state, by, reason):
                if int(old["judged_seq"] or 0) != judged_seq:
                    self._conn.execute("UPDATE thread_state SET judged_seq=? WHERE channel=? AND "
                                       "thread_key=?", (judged_seq, channel, thread_key))
                stale = _ts.is_stale(state, by, old["at"], last, now - _ts.STALE_S)
                if stale != bool(old["stale"]):
                    self._conn.execute("UPDATE thread_state SET stale=? WHERE channel=? AND "
                                       "thread_key=?", (int(stale), channel, thread_key))
                    old = {**old, "stale": stale}
                    self._emit("thread_state", channel, thread_key, self._state_event(old))
                return self._state_event(old)
            # The stale mark counts from the conversation, not the state: a
            # new state on a conversation quiet past a week is stale at once.
            stale = _ts.is_stale(state, by, now, last, now - _ts.STALE_S)
            new = {"channel": channel, "thread_key": thread_key, "state": state, "by": by,
                   "reason": reason or "", "at": now, "stale": stale,
                   "tap": _ts.waits_on_tap(state, by, reason),
                   "aside": _ts.put_aside(state, by, reason)}
            self._conn.execute(
                "INSERT INTO thread_state(channel, thread_key, state, by, reason, at, judged_seq, "
                "stale) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(channel, thread_key) DO UPDATE SET "
                "state=excluded.state, by=excluded.by, reason=excluded.reason, at=excluded.at, "
                "judged_seq=excluded.judged_seq, stale=excluded.stale",
                (channel, thread_key, state, by, new["reason"], new["at"], judged_seq, int(stale)))
            self._emit("thread_state", channel, thread_key, new)
            return new
        return self._transaction(run)

    def newest_seq(self, channel: str, thread_key: str) -> int | None:
        """The seq of the thread's newest message; None for a thread with none."""
        row = self._one("SELECT MAX(seq) AS s FROM messages WHERE channel=? AND thread_key=?",
                        (channel, thread_key))
        return int(row["s"]) if row and row["s"] is not None else None

    def note_origin(self, channel: str, thread_key: str, origin: str) -> None:
        """Record the notifier key of the automated post that opened a
        thread (chat_notify); the first one recorded stays."""
        if not (channel and thread_key and origin):
            return
        with self._lock:
            with self._conn:
                self._conn.execute("INSERT OR IGNORE INTO thread_origin(channel, thread_key, "
                                   "origin, at) VALUES (?,?,?,?)",
                                   (channel, thread_key, str(origin)[:80], time.time()))

    def thread_origin(self, channel: str, thread_key: str) -> str:
        row = self._one("SELECT origin FROM thread_origin WHERE channel=? AND thread_key=?",
                        (channel, thread_key))
        return str(row["origin"] or "") if row else ""

    def active_threads(self, since: float, limit: int) -> list[dict]:
        """The threads of channels that are not archived with a message
        posted after `since`, newest first: {"channel", "thread_key",
        "newest" (seq), "last_at"}."""
        rows = self._all(
            "SELECT m.channel AS channel, m.thread_key AS thread_key, MAX(m.seq) AS newest, "
            "MAX(m.posted_at) AS last_at FROM messages m JOIN channels c ON c.id = m.channel "
            "AND c.archived = 0 WHERE m.posted_at > ? GROUP BY m.channel, m.thread_key "
            "ORDER BY last_at DESC LIMIT ?", (float(since), int(limit)))
        return [dict(r) for r in rows]

    # A thread row with its state, for the rows the state table names: the
    # first message, reply_count, last_at, the state fields and the
    # channel's name, in one statement.
    _STATE_ROWS = (
        "SELECT m.*, x.n AS n, x.last_at AS last_at, x.st_state, x.st_by, x.st_reason, "
        "x.st_at, x.st_stale, x.channel_name FROM (SELECT s.channel, s.thread_key, "
        "s.state AS st_state, s.by AS st_by, s.reason AS st_reason, s.at AS st_at, "
        "s.stale AS st_stale, c.name AS channel_name, "
        "(SELECT MIN(seq) FROM messages WHERE channel=s.channel AND thread_key=s.thread_key) "
        "AS first, (SELECT COUNT(*) FROM messages WHERE channel=s.channel AND "
        "thread_key=s.thread_key) AS n, (SELECT MAX(posted_at) FROM messages WHERE "
        "channel=s.channel AND thread_key=s.thread_key) AS last_at FROM thread_state s "
        "JOIN channels c ON c.id = s.channel AND {where}) x JOIN messages m ON m.seq = x.first ")

    def _state_rows(self, rows: list[sqlite3.Row]) -> list[dict]:
        out = []
        waiting: dict[str, dict[str, int]] = {}
        for r in rows:
            j = self._thread_json(r)
            j["channel_name"] = r["channel_name"] or r["channel"]
            if j["channel"] not in waiting:
                waiting[j["channel"]] = self.waiting_cards(j["channel"])
            j["waiting"] = waiting[j["channel"]].get(j["thread_key"], 0)
            out.append(j)
        return out

    def needs(self, limit: int = 200, *, waits_on_you: bool = False) -> list[dict]:
        """Every conversation whose state is needs_you or waiting, in channels
        that are not archived: the thread row as threads() gives it, with
        `channel_name`; needs_you first, then newest first. What waits on a
        tap belongs to Action requests and is left out: a thread there the
        owner did not open, a thread that opens with a card, and a conversation
        whose only wait is its card. `waits_on_you` keeps only what
        activity.waits_on_you counts for a state: needs_you off the stale
        shelf (the engine and Today's own list read the whole set). One
        statement; it moves no read mark."""
        states = "s.state = 'needs_you' AND s.stale = 0" if waits_on_you else "s.state IN ('needs_you', 'waiting')"
        rows = self._all(self._STATE_ROWS.format(
            where=f"c.archived = 0 WHERE {states} "
                  "AND NOT (c.kind = 'dm' AND EXISTS (SELECT 1 FROM messages f WHERE "
                  "f.seq = (SELECT MIN(seq) FROM messages WHERE channel=s.channel AND "
                  "thread_key=s.thread_key) AND f.author != 'owner'))") +
            "WHERE m.kind NOT IN ('card', 'status') "
            "ORDER BY CASE x.st_state WHEN 'needs_you' THEN 0 ELSE 1 END, x.last_at DESC", ())
        out = [j for j in self._state_rows(rows) if not j["tap"]]
        return out[:int(limit)]

    def recent(self, limit: int = RECENT_LIMIT) -> dict:
        """The drawer's Recent list, {"threads", "as_of"}: the latest
        conversations (is_conversation) of every channel that is neither
        archived nor muted, newest message first, read in one snapshot whose
        `as_of` is the last event it takes in, as the counts carry it. Each
        row is a thread row as threads() gives it, with `channel_name` and
        `unread` (the thread's count, as `_counts` gives it). It moves no
        read mark."""
        def read() -> dict:
            names = {r["id"]: r["name"] or r["id"] for r in self._all(
                "SELECT id, name FROM channels WHERE archived = 0")}
            counts: dict[str, dict] = {}

            def unread(ch: str, key: str) -> int:
                if ch not in counts:
                    counts[ch] = {r["k"]: int(r["n"]) for r in self._unread_rows(ch)}
                return counts[ch].get(key, 0)
            rows = []
            cur = self._conn.execute(
                "SELECT t.channel AS channel, t.k AS k, c.kind AS ckind, f.kind AS fkind, "
                "f.author AS fauthor, substr(f.text, 1, 600) AS ftext, EXISTS (SELECT 1 FROM messages o "
                "INDEXED BY messages_thread WHERE o.channel = t.channel AND o.thread_key = t.k "
                "AND o.author = ?) AS owner_in FROM (SELECT channel, thread_key AS k, "
                "MIN(seq) AS first, MAX(posted_at) AS last_at, MAX(seq) AS newest FROM messages "
                "GROUP BY channel, thread_key) t JOIN channels c ON c.id = t.channel AND "
                "c.archived = 0 AND c.muted = 0 AND c.kind != 'digest' JOIN messages f "
                "ON f.seq = t.first WHERE f.kind NOT IN ('card', 'status') "
                "ORDER BY t.last_at DESC, t.newest DESC", (OWNER,))
            for r in cur:
                if len(rows) >= int(limit):
                    break
                if not is_conversation(r["ckind"], r["fkind"], r["fauthor"], r["ftext"],
                                       bool(r["owner_in"])):
                    continue
                got = self._all(self._THREAD_ROW, (r["channel"], r["k"]))
                if got:
                    j = self._thread_json(got[0])
                    j.update(channel_name=names[r["channel"]], unread=unread(r["channel"], r["k"]))
                    rows.append(j)
            return {"threads": rows, "as_of": self.max_event_seq()}
        return self._snapshot(read)

    def requests(self, channel: str, limit: int = REQUESTS_LIMIT, *, every: bool = False) -> dict:
        """Action requests' items in one snapshot, {"waiting", "done",
        "as_of"}: each card and status line of the channel (at the top or in
        a thread) and each thread there that opens with a plain message (a
        notice, or words the owner typed before), as the message JSON with
        `waiting` (a card whose buttons still act, thread_state.is_live_card)
        and, for a card that names the conversation it reports to, `origin`
        ({"channel", "thread_key", "kind", "name"}) when the store holds that
        channel. `working`: a status line that says Tacitus is acting on the
        press (action_requests.working), listed with the waiting ones;
        `next`: the request in this place a status line links to (the
        draft's Send request); `lines`: the bot's lines in its thread that
        belong to it (action_requests.lines_of: by tag, never by text). Then
        each gated card that lives in a conversation (_elsewhere: `elsewhere`
        and `place`), which the app lists as a link to it. Every waiting one, newest first; of the rest
        the newest `limit`. With one list on, only what action_requests.listed
        keeps: no card of a kind Home holds, no thread a reply turn opened;
        `every` reads them all (the bot's own read). It moves no read mark."""
        gated = self.one_list() and not every

        def read() -> dict:
            now = time.time()
            kinds = {r["id"]: (r["kind"], r["name"]) for r in self._all("SELECT id, kind, name FROM channels")}
            waiting, done = [], []
            ids = {r["id"] for r in self._all("SELECT id FROM messages WHERE channel=?", (channel,))}
            tags = {r["id"]: r["tag"] for r in self._all(
                "SELECT id, tag FROM message_tags WHERE channel=?", (channel,))}
            threads: dict[str, list] = {}
            for r in self._all("SELECT seq, id, thread_key, author, kind, text, posted_at, deleted_at "
                               "FROM messages WHERE channel=? ORDER BY seq", (channel,)):
                threads.setdefault(r["thread_key"], []).append(r)
            for r in self._all(
                    "SELECT * FROM messages WHERE channel=? AND deleted_at IS NULL AND (kind IN "
                    "('card', 'status') OR seq IN (SELECT MIN(seq) FROM messages WHERE channel=? "
                    "GROUP BY thread_key)) ORDER BY seq DESC", (channel, channel)):
                j = self._msg_json(r, 0)
                if gated and not _requests.listed(j, tags.get(j["id"], "")):
                    continue  # a Home item, or a reply turn's own thread
                j["waiting"] = _ts.is_live_card(j, now)
                j["working"] = _requests.working(j, now)
                nxt = _requests.next_request(j, channel)
                if nxt in ids:
                    j["next"] = nxt
                j["lines"] = _requests.lines_of(j, threads.get(j["thread_key"], []), tags)
                origin = _ts.card_origin(j.get("card"))
                if origin and origin[0] in kinds and origin[0] != channel:
                    kind, name = kinds[origin[0]]
                    j["origin"] = {"channel": origin[0], "thread_key": self.thread_of(*origin) or origin[1],
                                   "kind": kind, "name": name or origin[0]}
                if j["waiting"] or j["working"]:
                    waiting.append(j)
                elif len(done) < int(limit):
                    done.append(j)
            for j in self._elsewhere(channel, kinds, now):
                (waiting if j["waiting"] or j["working"] else done).append(j)
            done.sort(key=lambda j: -float(j.get("posted_at") or 0))
            return {"waiting": waiting[:REQUESTS_CAP], "done": done[:int(limit)],
                    "as_of": self.max_event_seq()}
        return self._snapshot(read)

    def _elsewhere(self, dm: str, kinds: dict, now: float) -> list[dict]:
        """The gated cards (action_requests.GATED) that live in a
        conversation and not in the DM (Where you answer: in the
        conversation), and their status lines, posted within the card's
        life (thread_state.CARD_LIVE_S), in channels not archived, newest
        first: each as the message JSON with `waiting` and `working` as in
        requests(), `elsewhere` true and `place` ({"channel", "thread_key",
        "kind", "name"}), the conversation the block links to. Action
        requests lists them as links, never as a second copy of the card."""
        out: list[dict] = []
        for r in self._all(
                "SELECT m.* FROM messages m JOIN channels c ON c.id = m.channel "
                "WHERE m.kind IN ('card', 'status') AND m.posted_at > ? AND m.channel != ? "
                "AND m.deleted_at IS NULL AND m.card IS NOT NULL AND c.archived = 0 "
                "AND c.kind != 'dm' ORDER BY m.seq DESC", (now - _ts.CARD_LIVE_S, dm)):
            j = self._msg_json(r, 0)
            if str((j.get("card") or {}).get("kind") or "") not in _requests.GATED:
                continue
            kind, name = kinds.get(j["channel"], ("", ""))
            j.update(waiting=_ts.is_live_card(j, now), working=_requests.working(j, now),
                     elsewhere=True, lines=[],
                     place={"channel": j["channel"], "thread_key": j["thread_key"], "kind": kind,
                            "name": name or j["channel"]})
            out.append(j)
        return out

    def waiting_elsewhere(self, dm: str) -> int:
        """How many gated cards outside the DM wait for a tap (_elsewhere):
        they count in Action requests' `waiting` as the cards there do."""
        now = time.time()
        kinds = {r["id"]: (r["kind"], r["name"]) for r in self._all("SELECT id, kind, name FROM channels")}
        return sum(1 for j in self._elsewhere(dm, kinds, now) if j["waiting"])

    # One thread's row as threads() gives it, by channel and thread key.
    _THREAD_ROW = (
        "SELECT m.*, t.n AS n, t.last_at AS last_at, s.state AS st_state, s.by AS st_by, "
        "s.reason AS st_reason, s.at AS st_at, s.stale AS st_stale FROM (SELECT MIN(seq) AS "
        "first, COUNT(*) AS n, MAX(posted_at) AS last_at FROM messages WHERE channel=? AND "
        "thread_key=?) t JOIN messages m ON m.seq = t.first LEFT JOIN thread_state s "
        "ON s.channel = m.channel AND s.thread_key = m.thread_key")

    def _thread_json(self, r: sqlite3.Row) -> dict:
        j = self._msg_json(r, int(r["n"]) - 1)
        j["last_at"] = r["last_at"]
        j.update(self._state_fields(r))
        return j

    def thread_row(self, channel: str, thread_key: str) -> dict | None:
        """One thread's row as threads() gives it, with `channel_name`; None
        when the thread has no state row or no messages."""
        rows = self._all(self._STATE_ROWS.format(
            where="1 WHERE s.channel = ? AND s.thread_key = ?"), (channel, thread_key))
        got = self._state_rows(rows)
        if not got:
            return None
        j = got[0]  # its reply line and the cards that wait on it, as threads() gives them
        if j.get("reply_count"):
            j.update({"last": v for v in self._last_replies(channel, [thread_key]).values()})
        cards = [self._msg_json(r, 0) for r in self._live_cards(channel) if r["thread_key"] == thread_key and r["seq"] != j.get("seq")]
        if cards:
            j["cards"] = cards
        return j

    # a conversation's cards in Action requests, the stale shelf, the nudge

    def _link(self, row: sqlite3.Row) -> None:
        """Link a stored message to the conversation it belongs to, inside
        the caller's transaction: a card to the conversation it reports back
        to (its card JSON's ea_channel and thread_ts, the card registry's
        link) and a bot's pointer ("... is in Action requests: [open it](...)",
        or "in your DM" on Slack and in what the store held before) to the
        card its link names. A link is kept once."""
        links: list[tuple[str, str, str, str]] = []
        origin = _ts.card_origin(_loads(row["card"])) if row["card"] else None
        if origin is not None:
            key = self.thread_of(origin[0], origin[1]) or origin[1]
            if (origin[0], key) != (row["channel"], row["thread_key"]):
                links.append((origin[0], key, row["channel"], row["id"]))
        text = row["text"] or ""
        if row["author"] == BOT and row["kind"] == "message" and _ts.names_card_place(text):
            links += [(row["channel"], row["thread_key"], ch, cid)
                      for ch, cid in _ts.pointer_targets(text)]
        for link in links:
            self._conn.execute("INSERT OR IGNORE INTO card_link(channel, thread_key, card_channel, "
                               "card_id, at) VALUES (?,?,?,?,?)", (*link, time.time()))

    def backfill_card_links(self) -> int:
        """Link the cards and pointers stored before the card_link table,
        once per store (the meta key `card_link_backfill`); how many
        messages it read (0 once done)."""
        if self._one("SELECT 1 FROM meta WHERE key='card_link_backfill'"):
            return 0

        def run() -> int:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE card IS NOT NULL OR (author=? AND kind='message' "
                "AND (text LIKE '%in your DM%' OR text LIKE '%in Action requests%'))",
                (BOT,)).fetchall()
            for r in rows:
                self._link(r)
            self._conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES "
                               "('card_link_backfill', ?)", (str(time.time()),))
            return len(rows)
        return self._transaction(run)

    def linked_cards(self, channel: str, thread_key: str) -> list[dict]:
        """The messages in other threads that the conversation links to
        (card_link), oldest first, each saying whether it is a history row.
        A link the store holds no message for (a card never copied here) is
        a row of kind `missing` with the link's card channel and message id
        ({"kind", "channel", "id", "card": None}), so no rule takes the cards
        it can see for all of them. A link with no card channel (one from
        history imported from Zulip, whose message ids are unique) matches
        the message by its id alone."""
        rows = self._all(
            "SELECT m.*, l.card_id AS link_id, l.card_channel AS link_channel FROM card_link l "
            "LEFT JOIN messages m ON "
            "m.id = l.card_id AND (l.card_channel = '' OR m.channel = l.card_channel) "
            "WHERE l.channel=? AND l.thread_key=? ORDER BY m.seq IS NULL, m.seq LIMIT ?",
            (channel, thread_key, _ts.LINK_CAP))
        out: list[dict] = []
        seen: set = set()
        for r in rows:
            if r["seq"] is None:
                out.append({"kind": "missing", "channel": r["link_channel"], "id": r["link_id"],
                            "card": None})
                continue
            if r["seq"] in seen or (r["channel"], r["thread_key"]) == (channel, thread_key):
                continue
            seen.add(r["seq"])
            j = self._msg_json(r, 0)
            j["history"] = bool(r["history"])
            out.append(j)
        return out

    def card_origins(self, refs: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """The conversations linked to any of these (channel, message id)."""
        want = {(str(c), str(i)) for c, i in refs}
        ids = sorted({i for _c, i in want})
        out: list[tuple[str, str]] = []
        for n in range(0, len(ids), 400):
            part = ids[n:n + 400]
            for r in self._all("SELECT channel, thread_key, card_channel, card_id FROM card_link "
                               f"WHERE card_id IN ({','.join('?' * len(part))})", tuple(part)):
                key = (r["channel"], r["thread_key"])
                if (not r["card_channel"] or (r["card_channel"], r["card_id"]) in want) \
                        and key not in out:
                    out.append(key)
        return out

    def linked_threads(self, limit: int) -> list[tuple[str, str]]:
        """The conversations that link to a card, in channels not archived,
        newest first."""
        rows = self._all(
            "SELECT l.channel AS channel, l.thread_key AS thread_key, MAX(m.posted_at) AS last_at "
            "FROM (SELECT DISTINCT channel, thread_key FROM card_link) l JOIN channels c "
            "ON c.id = l.channel AND c.archived = 0 JOIN messages m ON m.channel = l.channel "
            "AND m.thread_key = l.thread_key GROUP BY l.channel, l.thread_key "
            "ORDER BY last_at DESC LIMIT ?", (int(limit),))
        return [(r["channel"], r["thread_key"]) for r in rows]

    def mark_stale(self, before: float) -> int:
        """Set each state's stale mark from its conversation
        (thread_state.is_stale): a needs_you or waiting state whose
        conversation has been quiet since `before` or earlier (its newest
        message, the bot's nudges aside, or the owner's own tap when that is
        newer) is stale, and any other is not. Each mark that changes gets a
        `thread_state` event; how many changed."""
        def run() -> int:
            rows = self._conn.execute(
                "SELECT s.*, (SELECT MAX(m.posted_at) FROM messages m WHERE m.channel=s.channel "
                "AND m.thread_key=s.thread_key AND NOT EXISTS (SELECT 1 FROM nudges n WHERE "
                "n.channel=m.channel AND n.thread_key=m.thread_key AND n.msg_id=m.id)) AS last_at "
                "FROM thread_state s WHERE s.state IN ('needs_you', 'waiting') OR "
                "COALESCE(s.stale, 0) = 1").fetchall()
            changed = 0
            for r in rows:
                stale = _ts.is_stale(r["state"], r["by"], r["at"], r["last_at"], before)
                if stale == bool(r["stale"]):
                    continue
                self._conn.execute("UPDATE thread_state SET stale=? WHERE channel=? AND "
                                   "thread_key=?", (int(stale), r["channel"], r["thread_key"]))
                row = {k: r[k] for k in r.keys() if k != "last_at"}
                self._emit("thread_state", r["channel"], r["thread_key"],
                           self._state_event({**row, "stale": stale}))
                changed += 1
            return changed
        return self._transaction(run)

    def nudge_ids(self, channel: str, thread_key: str) -> set:
        """The ids of the bot's nudges in the thread."""
        return {r["msg_id"] for r in self._all("SELECT msg_id FROM nudges WHERE channel=? AND "
                                              "thread_key=?", (channel, thread_key))}

    def nudge_candidates(self, since_before: float, active_after: float,
                         limit: int) -> list[tuple[str, str]]:
        """The needs_you threads a rule or the model set (never one the owner
        set: Needs me), in channels not archived and with no nudge yet,
        whose owner last wrote at or before `since_before` (a thread the
        owner never wrote in is none) and that were active after
        `active_after` (the newest message): the longest waiting first."""
        rows = self._all(
            "SELECT channel, thread_key FROM (SELECT s.channel AS channel, "
            "s.thread_key AS thread_key, COALESCE((SELECT MAX(m.posted_at) FROM messages m "
            "WHERE m.channel = s.channel AND m.thread_key = s.thread_key AND m.author = ?), 0) "
            "AS since, COALESCE((SELECT MAX(m.posted_at) FROM messages m WHERE m.channel = "
            "s.channel AND m.thread_key = s.thread_key), 0) AS active FROM thread_state s "
            "JOIN channels c ON c.id = s.channel AND c.archived = 0 WHERE s.state = 'needs_you' "
            "AND s.by != 'owner' "
            "AND NOT EXISTS (SELECT 1 FROM nudges n WHERE n.channel = s.channel AND "
            "n.thread_key = s.thread_key)) WHERE since > 0 AND since <= ? AND active > ? "
            "ORDER BY since LIMIT ?",
            (OWNER, float(since_before), float(active_after), int(limit)))
        return [(r["channel"], r["thread_key"]) for r in rows]

    def post_nudge(self, channel: str, thread_key: str, text: str) -> dict | None:
        """The bot's nudge in a thread, once: the message (a bot message
        with its `message` event) and its row in `nudges`, in one
        transaction. None when the thread has one already, or has no
        messages."""
        def run() -> dict | None:
            if self._conn.execute("SELECT 1 FROM nudges WHERE channel=? AND thread_key=?",
                                  (channel, thread_key)).fetchone() or not \
                    self._conn.execute("SELECT 1 FROM messages WHERE channel=? AND thread_key=? "
                                       "LIMIT 1", (channel, thread_key)).fetchone():
                return None
            row = self._insert(channel, None, thread_key, BOT, "message", text, None, None,
                               time.time(), None, False)
            self._conn.execute("INSERT INTO nudges(channel, thread_key, msg_id, at) VALUES "
                               "(?,?,?,?)", (channel, thread_key, row["id"], row["posted_at"]))
            return row
        return self._transaction(run)

    def parents(self, channel: str, since_s: float, after_seq: int, limit: int) -> list[dict]:
        """Thread-opening messages posted after since_s with seq > after_seq,
        oldest first."""
        rows = self._all(
            "SELECT m.*, t.n AS n FROM messages m JOIN (SELECT MIN(seq) AS first, COUNT(*) AS n "
            "FROM messages WHERE channel=? GROUP BY thread_key) t ON m.seq = t.first "
            "WHERE m.posted_at > ? AND m.seq > ? ORDER BY m.seq LIMIT ?",
            (channel, float(since_s), int(after_seq), int(limit)))
        return [self._msg_json(r, int(r["n"]) - 1) for r in rows]

    def file(self, fid: str) -> dict | None:
        row = self._one("SELECT * FROM files WHERE id=?", (fid,))
        return dict(row) if row else None

    def next_number(self, table: str, prefix: str) -> int:
        """1 + the largest n among `<prefix><n>` ids in the channels or the
        files table."""
        if table not in ("channels", "files"):
            raise ValueError(table)
        rows = self._all(f"SELECT id FROM {table} WHERE id LIKE ?", (prefix + "%",))
        best = 0
        for r in rows:
            tail = str(r["id"])[len(prefix):]
            if tail.isdigit():
                best = max(best, int(tail))
        return best + 1

    def max_event_seq(self) -> int:
        row = self._one("SELECT MAX(seq) AS s FROM events")
        return int(row["s"] or 0) if row else 0

    def events_since(self, seq: int, limit: int = 500,
                     upto: int | None = None) -> list[tuple[int, str, str]]:
        """(seq, type, payload) of the logged events after `seq`, through
        `upto` when given, oldest first."""
        rows = self._all("SELECT seq, type, payload FROM events WHERE seq > ? AND "
                         "(? IS NULL OR seq <= ?) ORDER BY seq LIMIT ?",
                         (int(seq), upto, upto, int(limit)))
        return [(int(r["seq"]), r["type"], r["payload"]) for r in rows]

    # writes

    def _emit(self, typ: str, channel: str, mid: str, payload: dict) -> int:
        """Append an event inside the caller's transaction and queue it for
        every stream once the caller commits (the lock is held throughout)."""
        text = json.dumps(payload, separators=(",", ":"))
        cur = self._conn.execute("INSERT INTO events(at, type, channel, id, payload) "
                                 "VALUES (?,?,?,?,?)", (time.time(), typ, channel, mid, text))
        seq = int(cur.lastrowid)
        self._pending.append((seq, typ, text))
        return seq

    def _transaction(self, fn: Callable[[], Any]) -> Any:
        with self._lock:
            self._pending = []
            try:
                with self._conn:
                    result = fn()
            except BaseException:
                self._pending = []
                raise
            items, self._pending = self._pending, []
            self._deliver(items)
            self._emitted += len(items)
            if self._emitted >= 1000:
                self._emitted = 0
                self.prune_events()
            return result

    def _deliver(self, items: list[tuple[int, str, str]]) -> None:
        """Hand this process's committed events to the streams at once.
        When another process logged events after the last one handed on,
        those go first, read back from the log, so each stream sees the
        seqs in order. Caller holds the lock."""
        if not items:
            return
        if self._subs and items[0][0] > self._delivered + 1:
            self._catch_up(items[-1][0])
        else:
            for item in items:
                self._fan_out(item)
        self._delivered = max(self._delivered, items[-1][0])

    def _catch_up(self, upto: int | None = None) -> int:
        """Hand on the logged events after the last one handed on, through
        `upto` (all of them when None), oldest first; how many. Caller
        holds the lock."""
        n = 0
        while True:
            batch = self.events_since(self._delivered, 500, upto)
            for item in batch:
                self._fan_out(item)
                self._delivered = item[0]
            n += len(batch)
            if len(batch) < 500:
                return n

    def deliver_new(self) -> int:
        """Hand the streams the events another process appended since the
        last one handed on; how many. One `SELECT MAX(seq)` when there is
        nothing new; with no stream open the new events are passed over,
        since a stream that opens later replays from the log."""
        with self._lock:
            top = self.max_event_seq()
            if top <= self._delivered:
                return 0
            if not self._subs:
                self._delivered = top
                return 0
            return self._catch_up(top)

    def _fan_out(self, item: tuple[int, str, str]) -> None:
        for sub in list(self._subs):
            try:
                sub.q.put_nowait(item)
            except queue.Full:
                sub.dropped = True
                self._subs.remove(sub)

    def subscribe(self) -> _Sub:
        """A new stream's queue. Its `start` is read under the same lock as
        the queue joins, so no event falls between the two: each one after
        `start` is queued, and each one up to it is in the log."""
        sub = _Sub()
        with self._lock:
            self._subs.append(sub)
            sub.start = self.max_event_seq()
        return sub

    def unsubscribe(self, sub: _Sub) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    def close_subscribers(self) -> None:
        with self._lock:
            for sub in self._subs:
                sub.dropped = True
                try:
                    sub.q.put_nowait(None)
                except queue.Full:
                    pass
            self._subs = []

    def prune_events(self, keep_s: float = EVENT_KEEP_S) -> int:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("DELETE FROM events WHERE at < ?",
                                         (time.time() - keep_s,))
            return cur.rowcount

    # the status light (docs/webchat.md, Status light): the host's record of
    # what the light showed, the notices a poster left for it, the tick's
    # mark, and its `light` event

    # one-time pairing codes (docs/webchat.md, Pairing): only each code's
    # hash is kept, never the code

    def add_pair_code(self, code: str, ttl_s: float = PAIR_CODE_TTL_S, *, via: str = "",
                      by: str = "") -> float:
        """Keep the hash of a new one-time code; when it expires. It is the
        one live code: every earlier unspent one ends here. `via` is the
        surface that made it, `by` the paired browser it was made in ("" for
        any other sign-in). PairLimit past PAIR_MINT_MAX codes in
        PAIR_MINT_WINDOW_S.

        The deadline is kept twice, on the wall clock and on the monotonic
        clock (one for every process of this boot), with the mint's own
        reading of each: spend_pair_code needs all four to agree, so a wall
        clock stepped back extends nothing."""
        now, mono = time.time(), time.monotonic()
        expires = now + ttl_s
        with self._lock:
            with self._conn:
                row = self._conn.execute("SELECT value FROM meta WHERE key='pair_mints'").fetchone()
                try:
                    mints = [float(t) for t in json.loads(row["value"])] if row else []
                except (TypeError, ValueError):
                    mints = []
                # A time ahead of the clock still counts (the clock stepped
                # back), up to one window ahead.
                mints = [t for t in mints if now - PAIR_MINT_WINDOW_S < t <= now + PAIR_MINT_WINDOW_S]
                if len(mints) >= PAIR_MINT_MAX:
                    raise PairLimit(max(1.0, min(PAIR_MINT_WINDOW_S,
                                                 min(mints) + PAIR_MINT_WINDOW_S - now)))
                self._conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('pair_mints', ?)",
                                   (json.dumps(mints + [now]),))
                self._conn.execute("DELETE FROM pair_codes WHERE used IS NULL OR expires < ?",
                                   (now - 86400,))
                self._conn.execute(
                    "INSERT INTO pair_codes(hash, expires, used, minted, mono_from, mono_until, via, by) "
                    "VALUES (?, ?, NULL, ?, ?, ?, ?, ?)",
                    (_code_hash(code), expires, now, mono, mono + ttl_s, str(via)[:40], str(by)[:40]))
        return expires

    def spend_pair_code(self, code: str) -> dict | None:
        """`{"via", "by"}` once for a code that is kept, unused and
        unexpired, which this marks used in the same step; None after that,
        or for any other code. Unexpired means: before the deadline on the
        wall clock and on the monotonic clock, and not before the mint on
        either (a wall clock stepped back, or a restart of the computer,
        ends the code)."""
        with self._lock:
            with self._conn:
                return self._spend_pair_code(code)

    def _spend_pair_code(self, code: str) -> dict | None:
        """spend_pair_code's step, inside the caller's transaction."""
        now, mono = time.time(), time.monotonic()
        h = _code_hash(code)
        cur = self._conn.execute(
            "UPDATE pair_codes SET used=? WHERE hash=? AND used IS NULL AND expires>? "
            "AND minted<=? AND mono_from<=? AND mono_until>?",
            (now, h, now, now + PAIR_CLOCK_SLACK_S, mono, mono))
        if cur.rowcount != 1:
            return None
        row = self._conn.execute("SELECT via, by FROM pair_codes WHERE hash=?", (h,)).fetchone()
        return {"via": row["via"] or "", "by": row["by"] or ""}

    def pair_with_code(self, code: str, label: str, token: str) -> dict | None:
        """Spend a one-time code and keep the browser it pairs, in one
        transaction: `{"id", "secret", "via"}`, or None for a code that is
        not good. None too, with nothing changed, when `token` (the hash of
        the pairing token now) is empty; and when the paired browser the
        code was made in is gone, which ends the code."""
        if not token:
            return None
        with self._lock:
            with self._conn:
                spent = self._spend_pair_code(code)
                if spent is None:
                    return None
                made = self._add_pair_device(label, spent["via"], spent["by"], token)
                if made is None:
                    return None
                return {"id": made[0], "secret": made[1], "via": spent["via"]}

    def burn_pair_codes(self, code: str | None = None) -> int:
        """End every unspent code, or with `code` that one; how many ended."""
        with self._lock:
            with self._conn:
                if code is None:
                    cur = self._conn.execute("DELETE FROM pair_codes WHERE used IS NULL")
                else:
                    cur = self._conn.execute("DELETE FROM pair_codes WHERE used IS NULL AND hash=?",
                                             (_code_hash(code),))
                return cur.rowcount

    # browsers paired with a one-time code: each has a cookie of its own,
    # whose secret is kept as a hash, so one can be removed alone

    def add_pair_device(self, label: str, via: str, *, parent: str = "",
                        token: str = "") -> tuple[str, str] | None:
        """A new paired browser; (its id, its cookie's secret). `parent` is
        the paired browser whose code it used, `token` the hash of the
        pairing token now: a replaced token ends every paired browser.
        None when `parent` names a browser that is gone; ValueError for an
        empty `token`, under which no browser could sign in."""
        if not token:
            raise ValueError("a paired browser needs the hash of the pairing token")
        with self._lock:
            with self._conn:
                return self._add_pair_device(label, via, parent, token)

    def _add_pair_device(self, label: str, via: str, parent: str, token: str) -> tuple[str, str] | None:
        """add_pair_device's step, inside the caller's transaction. Rows
        past the cookie's lifetime or of another token go first, and with
        them each row whose parent went."""
        did, secret, now = secrets.token_hex(8), secrets.token_urlsafe(32), time.time()
        self._conn.execute("DELETE FROM pair_devices WHERE created < ? OR token != ?",
                           (now - COOKIE_MAX_AGE, token))
        while self._conn.execute(
                "DELETE FROM pair_devices WHERE COALESCE(parent, '') != '' AND parent NOT IN "
                "(SELECT id FROM pair_devices)").rowcount:
            pass
        if parent and self._conn.execute("SELECT 1 FROM pair_devices WHERE id=?",
                                         (parent,)).fetchone() is None:
            return None
        self._conn.execute(
            "INSERT INTO pair_devices(id, hash, created, seen, label, via, parent, token) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (did, _device_hash(secret), now, now, str(label)[:60], str(via)[:40], parent, token))
        return did, secret

    def pair_device(self, did: str, secret: str, token: str) -> dict | None:
        """The paired browser `did` when `secret` is its cookie's, it was
        paired under the pairing token whose hash is `token`, and it is not
        older than the cookie's lifetime; None otherwise. Its `seen` moves
        at most once per DEVICE_SEEN_EVERY_S."""
        now = time.time()
        row = self._one("SELECT * FROM pair_devices WHERE id=?", (did,))
        if row is None or not hmac.compare_digest(str(row["hash"]), _device_hash(secret)) \
                or not token or not hmac.compare_digest(str(row["token"] or ""), token) \
                or not row["created"] <= now + PAIR_CLOCK_SLACK_S < row["created"] + COOKIE_MAX_AGE:
            return None
        if now - (row["seen"] or 0) > DEVICE_SEEN_EVERY_S:
            with self._lock:
                with self._conn:
                    self._conn.execute("UPDATE pair_devices SET seen=? WHERE id=?", (now, did))
        return dict(row)

    def pair_device_live(self, did: str, token: str) -> bool:
        """Whether the paired browser `did` may still read: its row is
        there, under the pairing token whose hash is `token`, within the
        cookie's lifetime. An open stream asks this; a request shows its
        secret too (pair_device)."""
        row = self._one("SELECT created, token FROM pair_devices WHERE id=?", (did,))
        return row is not None and bool(token) \
            and hmac.compare_digest(str(row["token"] or ""), token) \
            and time.time() < (row["created"] or 0) + COOKIE_MAX_AGE

    def pair_device_family(self, did: str) -> set[str]:
        """`did` and each browser paired, at any remove, with a code made
        in it: what remove_pair_device(did) removes. Empty for an unknown id."""
        rows = self._all(
            "WITH RECURSIVE gone(id) AS (SELECT id FROM pair_devices WHERE id=? UNION "
            "SELECT d.id FROM pair_devices d JOIN gone g ON d.parent=g.id) SELECT id FROM gone", (did,))
        return {r["id"] for r in rows}

    def light_notice_last(self, kind: str) -> dict | None:
        """The newest kept notice of `kind`, read or not; None without one."""
        row = self._one("SELECT id, kind, at, read_at FROM light_notices WHERE kind=? "
                        "ORDER BY id DESC LIMIT 1", (str(kind),))
        return dict(row) if row else None

    def pair_devices(self, token: str) -> list[dict]:
        """The paired browsers under the pairing token whose hash is
        `token`, the newest first; never a secret or its hash."""
        rows = self._all("SELECT id, created, seen, label, via, parent FROM pair_devices "
                         "WHERE token=? AND created>? ORDER BY created DESC, id",
                         (token, time.time() - COOKIE_MAX_AGE))
        return [dict(r) for r in rows]

    def remove_pair_device(self, did: str) -> list[dict]:
        """Remove a paired browser, and with it each browser paired with a
        code made in it, the unspent codes made in them and their push
        subscriptions; the rows removed ([] for an unknown id)."""
        with self._lock:
            with self._conn:
                rows = [dict(r) for r in self._conn.execute(
                    "WITH RECURSIVE gone(id) AS (SELECT id FROM pair_devices WHERE id=? UNION "
                    "SELECT d.id FROM pair_devices d JOIN gone g ON d.parent=g.id) "
                    "SELECT id, label FROM pair_devices WHERE id IN (SELECT id FROM gone)", (did,))]
                for r in rows:
                    self._conn.execute("DELETE FROM pair_devices WHERE id=?", (r["id"],))
                    self._conn.execute("DELETE FROM pair_codes WHERE used IS NULL AND by=?", (r["id"],))
                    self._conn.execute("DELETE FROM push_subscriptions WHERE pair_device=?", (r["id"],))
                return rows

    def _meta_get(self, key: str) -> str | None:
        row = self._one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else None

    def _meta_set(self, key: str, value: str) -> None:
        with self._lock:
            with self._conn:
                self._conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                                   (key, value))

    def light_memory(self) -> dict:
        """The host's record of what the light showed; {} when there is none
        or it does not read as an object."""
        data = _loads(self._meta_get(LIGHT_MEMORY_KEY))
        return data if isinstance(data, dict) else {}

    def set_light_memory(self, memory: dict) -> None:
        self._meta_set(LIGHT_MEMORY_KEY, json.dumps(memory, separators=(",", ":")))

    def light_mark(self, at: float | None = None) -> None:
        """The serving bot's tick ran now: the light is on (light_alive)."""
        self._meta_set(LIGHT_TICK_KEY, str(time.time() if at is None else float(at)))

    def light_alive(self, within_s: float) -> bool:
        """True when the bot's light ticked in the last `within_s` seconds,
        so an alert handed to it shows (chat_notify)."""
        try:
            return time.time() - float(self._meta_get(LIGHT_TICK_KEY) or 0) <= within_s
        except (TypeError, ValueError):
            return False

    def light_notice_add(self, kind: str, text: str, at: float | None = None, *, read: bool = False) -> int:
        """Keep an alert the owner must read (chat_notify, a notice kind)
        until it is marked read, or with `read` a report that is a history
        entry (an `event:<kind>`, read as it comes); its id. Read rows older
        than LIGHT_NOTICE_READ_KEEP_S go, and past LIGHT_NOTICES_KEEP the
        oldest read ones."""
        now = time.time() if at is None else float(at)
        with self._lock:
            with self._conn:
                cur = self._conn.execute("INSERT INTO light_notices(kind, text, at, read_at) "
                                         "VALUES (?,?,?,?)", (str(kind)[:60], str(text), now,
                                                              now if read else None))
                self._conn.execute("DELETE FROM light_notices WHERE read_at IS NOT NULL AND "
                                   "read_at < ?", (now - LIGHT_NOTICE_READ_KEEP_S,))
                self._conn.execute(
                    "DELETE FROM light_notices WHERE read_at IS NOT NULL AND id NOT IN "
                    "(SELECT id FROM light_notices ORDER BY id DESC LIMIT ?)", (LIGHT_NOTICES_KEEP,))
            return int(cur.lastrowid)

    def light_notices(self, *, unread: bool = True) -> list[dict]:
        """The notices, oldest first: the unread ones, or every kept one."""
        rows = self._all("SELECT id, kind, text, at, read_at FROM light_notices"
                         + (" WHERE read_at IS NULL" if unread else "") + " ORDER BY id")
        return [dict(r) for r in rows]

    def light_notice(self, nid: int) -> dict | None:
        """One kept notice or report by its id, with its text; None when gone."""
        row = self._one("SELECT id, kind, text, at, read_at FROM light_notices WHERE id=?", (int(nid),))
        return dict(row) if row else None

    def light_events_since(self, seq: int) -> list[dict]:
        """The reports kept after id `seq` (kind `event:...`), oldest first,
        without their text."""
        return [dict(r) for r in self._all("SELECT id, kind, at FROM light_notices WHERE id > ? AND "
                                           "kind LIKE 'event:%' ORDER BY id", (int(seq),))]

    def light_opened(self) -> float | None:
        """When the owner last opened the status sheet; None before any."""
        try:
            raw = self._meta_get(LIGHT_OPENED_KEY)
            return None if raw is None else float(raw)
        except (TypeError, ValueError):
            return None

    def light_open(self, at: float | None = None) -> None:
        """The owner opened the status sheet now: the history's quiet mark goes."""
        self._meta_set(LIGHT_OPENED_KEY, str(time.time() if at is None else float(at)))

    def light_notice_read(self, nid: int, at: float | None = None) -> dict | None:
        """Mark a notice read; its row, None when there is no such notice."""
        now = time.time() if at is None else float(at)
        with self._lock:
            with self._conn:
                self._conn.execute("UPDATE light_notices SET read_at=? WHERE id=? AND read_at IS NULL",
                                   (now, int(nid)))
            row = self._conn.execute("SELECT id, kind, text, at, read_at FROM light_notices "
                                     "WHERE id=?", (int(nid),)).fetchone()
        return dict(row) if row else None

    def light_emit(self, payload: dict) -> int:
        """Append a `light` event: the light's summary, for every open app."""
        return self._transaction(lambda: self._emit("light", "", "", payload))

    # Home (docs/webchat.md, Home)

    def home_get(self, name: str) -> dict:
        """One of Home's records (`home:<name>`); {} when there is none."""
        data = _loads(self._meta_get(HOME_KEY_PREFIX + name))
        return data if isinstance(data, dict) else {}

    def home_set(self, name: str, value: dict) -> None:
        self._meta_set(HOME_KEY_PREFIX + name, json.dumps(value, separators=(",", ":")))

    def home_mark(self, at: float | None = None) -> None:
        """The serving bot's Home ticked now (home_alive)."""
        self._meta_set(HOME_TICK_KEY, str(time.time() if at is None else float(at)))

    def home_alive(self, within_s: float) -> bool:
        """True when the bot's Home ticked in the last `within_s` seconds, so
        a briefing handed to it shows (chat_notify)."""
        try:
            return time.time() - float(self._meta_get(HOME_TICK_KEY) or 0) <= within_s
        except (TypeError, ValueError):
            return False

    def home_report(self, kind: str, text: str, at: float | None = None) -> None:
        """Keep the briefing text the briefing lane handed to Home: the
        newest of each kind (`report:<kind>`), its text and time alone."""
        self.home_set(f"report:{kind}", {"text": str(text), "at": time.time() if at is None else float(at)})

    def home_emit(self, payload: dict) -> int:
        """Append a `home` event: Home changed, and each open app reads it
        again."""
        return self._transaction(lambda: self._emit("home", "", "", payload))

    def home_item_emit(self, ref: str) -> int:
        """Append a `home-item` event: the deeper briefing of one Home item
        changed (home_deeper), and an app that shows that item open reads
        it again."""
        return self._transaction(lambda: self._emit("home-item", "", "", {"ref": str(ref)[:200]}))

    def upsert_channel(self, cid: str, name: str, kind: str, archived: bool = False,
                       description: str | None = None, muted: bool | None = None) -> dict:
        """Write a channel row; a `channel` event when it changed. A
        reserved id (RESERVED_CHANNEL_IDS) is refused with ValueError.
        `muted` None keeps the row's mute; a new row starts muted when it
        is a digest channel (MUTED_KINDS)."""
        if str(cid).strip().lower() in RESERVED_CHANNEL_IDS:
            raise ValueError(f"{cid!r} is a reserved channel id")
        kind = kind if kind in KINDS else "room"

        def run() -> dict:
            row = self._conn.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
            desc = description if description is not None else (row["description"] if row else "")
            mute = muted if muted is not None else (
                bool(row["muted"]) if row else kind in MUTED_KINDS)
            new = (name or (row["name"] if row else "") or cid, kind, int(bool(archived)), desc or "",
                   int(bool(mute)))
            if row is None:
                self._conn.execute("INSERT INTO channels(id, name, kind, archived, description, "
                                   "muted, color) VALUES (?,?,?,?,?,?,?)",
                                   (cid, *new, _new_room_color() if kind == "room" else None))
            elif (row["name"], row["kind"], row["archived"], row["description"],
                  row["muted"]) != new:
                self._conn.execute("UPDATE channels SET name=?, kind=?, archived=?, description=?, "
                                   "muted=? WHERE id=?", (*new, cid))
            else:
                return self._channel_json(row)
            out = self._channel_json(self._conn.execute(
                "SELECT * FROM channels WHERE id=?", (cid,)).fetchone())
            self._emit("channel", cid, cid, out)
            return out
        return self._transaction(run)

    def set_channel(self, cid: str, **fields: Any) -> dict | None:
        """Change some of a channel's fields; None when there is no such
        channel."""
        row = self.channel(cid)
        if row is None:
            return None
        return self.upsert_channel(cid, fields.get("name", row["name"]),
                                   fields.get("kind", row["kind"]),
                                   fields.get("archived", row["archived"]),
                                   fields.get("description", row["description"]),
                                   fields.get("muted", row["muted"]))

    def set_color(self, cid: str, color: str) -> dict | None:
        """Set a room's color; a `channel` event when it changed. None when
        there is no such channel."""
        def run() -> dict | None:
            row = self._conn.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
            if row is None or (row["color"] or "") == color:
                return self._channel_json(row) if row else None
            self._conn.execute("UPDATE channels SET color=? WHERE id=?", (color, cid))
            out = self._channel_json(self._conn.execute(
                "SELECT * FROM channels WHERE id=?", (cid,)).fetchone())
            self._emit("channel", cid, cid, out)
            return out
        return self._transaction(run)

    def set_pinned(self, cid: str, pinned: bool) -> dict | None:
        """Pin a room to the top bar, or let it go; a `channel` event when it
        changed. None when there is no such channel."""
        def run() -> dict | None:
            row = self._conn.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
            if row is None or bool(row["pinned"]) == pinned:
                return self._channel_json(row) if row else None
            self._conn.execute("UPDATE channels SET pinned=? WHERE id=?", (int(pinned), cid))
            out = self._channel_json(self._conn.execute(
                "SELECT * FROM channels WHERE id=?", (cid,)).fetchone())
            self._emit("channel", cid, cid, out)
            return out
        return self._transaction(run)

    def color_rooms(self) -> int:
        """Give each room with no color one at random (a store from before
        room colors, or a room a primary made); how many."""
        rows = self._all("SELECT id FROM channels WHERE kind='room' AND (color IS NULL OR color='')")
        for r in rows:
            self.set_color(r["id"], _new_room_color())
        return len(rows)

    def mute_once(self, cid: str) -> bool:
        """Mute channel `cid` the first time it is named here, once per
        store (the meta key MUTE_DEFAULT_KEY + cid); True when it was named
        now. An unmute after it stays. A channel the store lacks is not
        named, so the default waits for it."""
        key = MUTE_DEFAULT_KEY + str(cid or "")
        if not cid or self._one("SELECT 1 FROM meta WHERE key=?", (key,)):
            return False

        def run() -> bool:
            row = self._conn.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
            if row is None:
                return False
            self._conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                               (key, str(time.time())))
            if not row["muted"] and row["kind"] not in MUTE_FIXED:
                self._conn.execute("UPDATE channels SET muted=1 WHERE id=?", (cid,))
                self._emit("channel", cid, cid, self._channel_json(self._conn.execute(
                    "SELECT * FROM channels WHERE id=?", (cid,)).fetchone()))
            return True
        return self._transaction(run)

    def add_message(self, channel: str, *, mid: str | None, thread_key: str | None,
                    author: str, kind: str, text: str = "", card: dict | None = None,
                    file: dict | None = None, posted_at: float | None = None,
                    event: str | None = None, history: bool = False) -> dict:
        """Insert a message and its event. With no mid the store mints
        `w<seq>`, and with no thread_key the message opens `t<seq>`. Its
        updated_at starts at posted_at; every change raises it (the app
        reads a row whose two times differ as an edit). A `history` row (a
        message from the primary's past) gets no event and never counts as
        unread. A live row of the owner's goes to `on_owner` after it is
        stored."""
        at = posted_at if posted_at is not None else time.time()
        row = self._transaction(lambda: self._insert(
            channel, mid, thread_key, author, kind, text, card, file, at, event, history))
        if author == OWNER and not history and self.on_owner is not None:
            try:
                self.on_owner(row)
            except Exception:
                log.exception("web chat: the owner's message hook failed")
        return row

    def _insert(self, channel: str, mid: str | None, thread_key: str | None, author: str,
                kind: str, text: str, card: dict | None, file: dict | None, at: float,
                event: str | None, history: bool) -> dict:
        """add_message's insert, inside the caller's transaction; it links a
        card or a pointer to a card to its conversation (_link). The owner's
        words go in as the host keeps them (owner_text.keep), from this
        first write on."""
        if author == OWNER:
            text = _owner_text.keep(text or "")
        cur = self._conn.execute(
            "INSERT INTO messages(channel, id, thread_key, author, kind, text, card, file, "
            "reactions, posted_at, updated_at, history) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (channel, mid, thread_key, author, kind, text or "",
             json.dumps(card) if card is not None else None,
             json.dumps(file) if file is not None else None, "[]", at, at, int(bool(history))))
        seq = int(cur.lastrowid)
        if mid is None or thread_key is None:
            self._conn.execute("UPDATE messages SET id=?, thread_key=? WHERE seq=?",
                               (mid if mid is not None else f"w{seq}",
                                thread_key if thread_key is not None else f"t{seq}", seq))
        row = self._conn.execute("SELECT * FROM messages WHERE seq=?", (seq,)).fetchone()
        tag = getattr(_POST_TAG, "tag", "")
        if tag and not history:
            self._conn.execute("INSERT OR REPLACE INTO message_tags(channel, id, tag) VALUES "
                               "(?,?,?)", (channel, row["id"], tag))
        self._link(row)
        self._index(seq, row["text"] or "")
        out = self._msg_json(row)
        if not history:
            self._emit(event or ("message" if kind == "message" else kind), channel,
                       row["id"], out)
        return out

    def newest_in_thread(self, channel: str, thread_key: str) -> float | None:
        """The posted_at of the thread's newest message; None for a thread
        with none."""
        row = self._one("SELECT MAX(posted_at) AS t FROM messages WHERE channel=? AND "
                        "thread_key=?", (channel, thread_key))
        return float(row["t"]) if row and row["t"] is not None else None

    def touch_channel(self, cid: str, **extra: Any) -> dict | None:
        """Append a `channel` event carrying the channel's row as it is now
        (its last_at and unread), with the keys of `extra` over it (the
        front end's `hidden`), so an open app reads it again; None when
        there is no such channel."""
        def run() -> dict | None:
            row = self._conn.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
            if row is None:
                return None
            out = {**self._channel_json(row), **extra}
            self._emit("channel", cid, cid, out)
            return out
        return self._transaction(run)

    def note_release(self, bundle: str) -> int:
        """Append a `release` event naming the bundle the bot signs now, so
        an open app looks for the new release at once; its seq."""
        return self._transaction(lambda: self._emit("release", "", bundle, {"bundle": bundle}))

    def change_message(self, channel: str, mid: str, event: str,
                       **fields: Any) -> dict | None:
        """Change a message's fields (text, kind, card, file, reactions) and
        append `event`; None when there is no such message. A message the
        owner removed keeps no text, card or file: a change to those is
        dropped. A new text of the owner's is kept as the host keeps it
        (owner_text.keep)."""
        bad = set(fields) - {"text", "kind", "card", "file", "reactions"}
        if bad:
            raise ValueError(f"not a message field: {sorted(bad)}")

        def run() -> dict | None:
            row = self._conn.execute("SELECT * FROM messages WHERE channel=? AND id=?",
                                     (channel, mid)).fetchone()
            if row is None:
                return None
            change = {k: v for k, v in fields.items()
                      if row["deleted_at"] is None or k not in ("text", "card", "file")}
            if not change:
                return self._msg_json(row)
            if "text" in change and row["author"] == OWNER:
                change["text"] = _owner_text.keep(change["text"] or "")
            sets, args = ["updated_at=?"], [time.time()]
            for key, val in change.items():
                if key in ("card", "file", "reactions"):
                    val = json.dumps(val) if val is not None else None
                sets.append(f"{key}=?")
                args.append(val)
            self._conn.execute(f"UPDATE messages SET {', '.join(sets)} WHERE seq=?",
                               (*args, row["seq"]))
            new = self._conn.execute("SELECT * FROM messages WHERE seq=?", (row["seq"],)).fetchone()
            if "card" in change or "text" in change:
                self._link(new)
            if "text" in change:
                self._index(row["seq"], new["text"] or "")
            out = self._msg_json(new)
            self._emit(event, channel, mid, out)
            return out
        return self._transaction(run)

    # the owner's own edits, removals and reactions (the web app's)

    def _owner_write(self, channel: str, mid: str, event: str,
                     change: Callable[[sqlite3.Row], dict | None]) -> dict | None:
        """Read the message, ask `change` for its new columns (None: nothing
        to write), write them and append `event`, in one transaction; the
        message JSON, or None when there is no such message."""
        def run() -> dict | None:
            row = self._conn.execute("SELECT * FROM messages WHERE channel=? AND id=?",
                                     (channel, mid)).fetchone()
            if row is None:
                return None
            cols = change(row)
            if not cols:
                return self._msg_json(row)
            self._conn.execute(f"UPDATE messages SET {', '.join(f'{k}=?' for k in cols)} "
                               "WHERE seq=?", (*cols.values(), row["seq"]))
            if "text" in cols:
                self._index(row["seq"], cols["text"])
            out = self._msg_json(self._conn.execute("SELECT * FROM messages WHERE seq=?",
                                                    (row["seq"],)).fetchone())
            self._emit(event, channel, mid, out)
            return out
        return self._transaction(run)

    def owner_edit(self, channel: str, mid: str, text: str) -> dict | None:
        """The owner's new text for a message: the text it replaces joins the
        row's edit history (`edits`, a JSON list of {"text", "at"}) and
        updated_at rises, with an `update` event. The same text writes
        nothing. The new text is kept as the host keeps it (owner_text.keep)."""
        text = _owner_text.keep(text or "")

        def change(row: sqlite3.Row) -> dict | None:
            if (row["text"] or "") == text:
                return None
            now = time.time()
            edits = [*(_loads(row["edits"]) or []), {"text": row["text"] or "", "at": now}]
            return {"text": text, "edits": json.dumps(edits), "updated_at": now}
        return self._owner_write(channel, mid, "update", change)

    def owner_remove(self, channel: str, mid: str) -> dict | None:
        """The owner removed a message: the row stays, marked (`deleted_at`),
        with no text, no edit history and none of the owner's reactions,
        with an `update` event. A removed row is left as it is."""
        def change(row: sqlite3.Row) -> dict | None:
            if row["deleted_at"] is not None:
                return None
            now = time.time()
            return {"text": "", "edits": None, "owner_reactions": None, "deleted_at": now,
                    "updated_at": now}
        return self._owner_write(channel, mid, "update", change)

    def toggle_owner_reaction(self, channel: str, mid: str, name: str) -> dict | None:
        """Add the owner's reaction `name` to a message, or take it away when
        it is there, with a `reaction` event; updated_at stays (a reaction
        is no edit). The bot's own marks (`reactions`) are not touched."""
        def change(row: sqlite3.Row) -> dict:
            have = _loads(row["owner_reactions"]) or []
            return {"owner_reactions": json.dumps(
                [r for r in have if r != name] if name in have else [*have, name])}
        return self._owner_write(channel, mid, "reaction", change)

    def toggle_reaction(self, channel: str, mid: str, name: str, on: bool) -> dict | None:
        """Add or remove a reaction; the message JSON when it changed, None
        when the message is missing or already in that state."""
        def run() -> dict | None:
            row = self._conn.execute("SELECT * FROM messages WHERE channel=? AND id=?",
                                     (channel, mid)).fetchone()
            if row is None:
                return None
            have = _loads(row["reactions"]) or []
            if on == (name in have):
                return None
            have = [*have, name] if on else [r for r in have if r != name]
            self._conn.execute("UPDATE messages SET reactions=? WHERE seq=?",
                               (json.dumps(have), row["seq"]))
            out = self._msg_json(self._conn.execute("SELECT * FROM messages WHERE seq=?",
                                                    (row["seq"],)).fetchone())
            self._emit("reaction", channel, mid, out)
            return out
        return self._transaction(run)

    def clear_turn_controls(self) -> None:
        """Remove controls left by the previous bot process."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT channel, id, reactions FROM messages WHERE reactions LIKE ?",
                (f"%{TURN_CONTROL_PREFIX}%",)).fetchall()
        for row in rows:
            for mark in _loads(row["reactions"]) or []:
                if mark.startswith(TURN_CONTROL_PREFIX):
                    self.toggle_reaction(row["channel"], row["id"], mark, False)

    def add_file(self, fid: str | None, channel: str, name: str, data: bytes,
                 mimetype: str) -> dict:
        """Keep a file's bytes under the files dir and record them; the
        row. With no fid the store mints the next `f<n>`; the row goes in
        before the bytes take its name, and a minted id another process
        took first is minted again, so two uploads never share an id."""
        self.files_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.files_dir / f"incoming-{secrets.token_hex(12)}"
        _write_private(tmp, data)
        mint = fid is None
        verb = "INSERT" if mint else "INSERT OR REPLACE"
        try:
            with self._lock:
                while True:
                    if mint:
                        fid = f"f{self.next_number('files', 'f')}"
                    disk = self.files_dir / hashlib.sha256(fid.encode("utf-8")).hexdigest()[:32]
                    try:
                        with self._conn:
                            self._conn.execute(
                                f"{verb} INTO files(id, channel, name, path, mimetype, size, "
                                "at) VALUES (?,?,?,?,?,?,?)",
                                (fid, channel, name, str(disk), mimetype, len(data), time.time()))
                    except sqlite3.IntegrityError:
                        if mint:
                            continue
                        raise
                    break
                os.replace(tmp, disk)
                return self.file(fid) or {}
        finally:
            if tmp.exists():
                tmp.unlink()

    def remove_file(self, fid: str) -> bool:
        """Take a file out: its record and its bytes; True when there was
        one. Only code that made the file calls it (a commute's text once
        its window closed, commute.sweep)."""
        with self._lock:
            row = self.file(fid)
            if row is None:
                return False
            with self._conn:
                self._conn.execute("DELETE FROM files WHERE id=?", (fid,))
            try:
                Path(row["path"]).unlink()
            except FileNotFoundError:
                pass
        return True

    # read marks (docs/webchat.md, Unread)

    def _set_floor(self, channel: str, seq: int) -> None:
        """Raise the channel's floor to `seq` (never lower it) and drop the
        thread marks under it, inside the caller's transaction."""
        self._conn.execute("INSERT INTO reads(channel, seq) VALUES (?, ?) ON CONFLICT(channel) "
                           "DO UPDATE SET seq=MAX(COALESCE(seq, 0), excluded.seq)",
                           (channel, int(seq)))
        self._conn.execute("DELETE FROM thread_reads WHERE channel=? AND seq <= "
                           "(SELECT seq FROM reads WHERE channel=?)", (channel, channel))

    def _read_event(self, channel: str, thread_key: str) -> dict:
        """The `read` event's payload, inside the caller's transaction:
        {"channel", "thread_key", **_counts}."""
        return {"channel": channel, "thread_key": thread_key, **self._counts(channel)}

    def mark_read(self, channel: str) -> dict:
        """Every message of the channel is read: its floor rises to its
        newest message, with a `read` event (`thread_key` ""); the payload."""
        def run() -> dict:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute("SELECT MAX(seq) AS s FROM messages WHERE channel=?",
                                     (channel,)).fetchone()
            self._set_floor(channel, int(row["s"] or 0))
            out = self._read_event(channel, "")
            self._emit("read", channel, "", out)
            return out
        return self._transaction(run)

    def mark_thread_read(self, channel: str, thread_key: str,
                         upto: int | None = None) -> dict | None:
        """The owner read the thread: its read mark moves to its newest
        message, or to `upto` when that is older (the newest message the
        app showed, so one that landed since stays unread). A mark never
        moves back. A move that changes the channel's counts appends a
        `read` event with them. The channel's floor then rises to just
        under its oldest unread message (to its newest message when none
        is left), which keeps the counts' reads short and turns nothing
        unread. The payload, as the event carries it; None for a thread
        with no messages. One write transaction from the first read, so
        another process's write lands wholly before or after it."""
        def run() -> dict | None:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute("SELECT MAX(seq) AS s FROM messages WHERE channel=? AND "
                                     "thread_key=?", (channel, thread_key)).fetchone()
            if row is None or row["s"] is None:
                return None
            to = int(row["s"]) if upto is None else min(int(upto), int(row["s"]))
            # Where the thread is read to now: its mark, or the floor above it.
            now = self._conn.execute(
                "SELECT MAX(COALESCE((SELECT seq FROM thread_reads WHERE channel=? AND "
                "thread_key=?), 0), COALESCE((SELECT seq FROM reads WHERE channel=?), 0)) AS s",
                (channel, thread_key, channel)).fetchone()
            if to <= int(now["s"] or 0):
                return self._read_event(channel, thread_key)
            before = {r["k"]: int(r["n"]) for r in self._unread_rows(channel)}
            self._conn.execute("INSERT INTO thread_reads(channel, thread_key, seq) VALUES (?,?,?) "
                               "ON CONFLICT(channel, thread_key) DO UPDATE SET seq=excluded.seq",
                               (channel, thread_key, to))
            firsts = [int(r["first"]) for r in self._unread_rows(channel)]
            newest = self._conn.execute("SELECT COALESCE(MAX(seq), 0) FROM messages WHERE "
                                        "channel=?", (channel,)).fetchone()[0]
            self._set_floor(channel, min(firsts) - 1 if firsts else int(newest))
            out = self._read_event(channel, thread_key)
            if out["unread_threads"] != before:
                self._emit("read", channel, thread_key, out)
            return out
        return self._transaction(run)

    # web push: the browsers' subscriptions and the pushes queued for later

    def push_subscribe(self, endpoint: str, keys: dict,
                       keep: int = web_push.MAX_SUBSCRIPTIONS, device: str | None = None,
                       pair_device: str | None = None) -> None:
        """Keep a subscription (a renewed one starts with no failures, and
        `last_seen` is now); past `keep`, the ones that have gone longest
        without a delivery go. `device` is the relay device it belongs to
        (removing that device drops it), `pair_device` the browser paired
        with a one-time code (the same); a renewal without one keeps the one
        recorded."""
        now = time.time()
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO push_subscriptions(endpoint, keys, created_at, last_ok, failures, "
                    "last_seen, device, pair_device) VALUES (?,?,?,NULL,0,?,?,?) "
                    "ON CONFLICT(endpoint) DO UPDATE "
                    "SET keys=excluded.keys, failures=0, last_seen=excluded.last_seen, "
                    "device=COALESCE(excluded.device, push_subscriptions.device), "
                    "pair_device=COALESCE(excluded.pair_device, push_subscriptions.pair_device)",
                    (endpoint, json.dumps(keys), now, now, device, pair_device))
                self._conn.execute(
                    "DELETE FROM push_subscriptions WHERE endpoint NOT IN (SELECT endpoint FROM "
                    "push_subscriptions ORDER BY MAX(COALESCE(last_ok, 0), created_at) DESC "
                    "LIMIT ?)", (int(keep),))

    def push_unsubscribe(self, endpoint: str) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("DELETE FROM push_subscriptions WHERE endpoint=?",
                                         (endpoint,))
            return cur.rowcount > 0

    def push_subscriptions(self) -> list[dict]:
        rows = self._all("SELECT * FROM push_subscriptions ORDER BY created_at")
        return [{**dict(r), "keys": _loads(r["keys"]) or {}} for r in rows]

    @staticmethod
    def push_id(endpoint: str) -> str:
        """A subscription's id in the app's list: a hash of its endpoint, so
        the list never shows the endpoint's secret path."""
        return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()[:16]

    def push_list(self) -> list[dict]:
        """The subscriptions as the app lists them: id, the push service's
        host, when made, last posted by the app and last delivered."""
        out = []
        for r in self._all("SELECT endpoint, created_at, last_ok, failures, last_seen "
                           "FROM push_subscriptions ORDER BY created_at"):
            out.append({"id": self.push_id(r["endpoint"]),
                        "host": urllib.parse.urlsplit(r["endpoint"]).hostname or "",
                        "created_at": r["created_at"],
                        "last_seen": r["last_seen"] or r["created_at"],
                        "last_ok": r["last_ok"], "failures": int(r["failures"] or 0)})
        return out

    def push_revoke(self, sub_id: str) -> bool:
        """Drop the subscription whose id (push_id) is `sub_id`."""
        with self._lock:
            for r in self._conn.execute("SELECT endpoint FROM push_subscriptions").fetchall():
                if hmac.compare_digest(self.push_id(r["endpoint"]), str(sub_id)):
                    return self.push_unsubscribe(r["endpoint"])
        return False

    def push_check_token(self, pair_hash: str) -> int:
        """Drop every subscription when the pairing token's hash differs
        from the one recorded; record it. The number dropped. An empty hash
        (no token readable here) changes nothing, and the first hash a
        store sees is recorded with its subscriptions kept."""
        if not pair_hash:
            return 0
        with self._lock:
            with self._conn:
                row = self._conn.execute("SELECT value FROM meta WHERE key='pair_hash'").fetchone()
                if row is not None and hmac.compare_digest(str(row["value"]), pair_hash):
                    return 0
                dropped = 0
                if row is not None:
                    dropped = self._conn.execute("DELETE FROM push_subscriptions").rowcount
                self._conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES "
                                   "('pair_hash', ?)", (pair_hash,))
        if dropped:
            log.warning("web push: the pairing token changed; %d subscription(s) dropped",
                        dropped)
        return dropped

    def push_drop_devices(self, keep: set[str]) -> int:
        """Drop each subscription that names a relay device not in `keep`
        (a device removed); the number dropped."""
        with self._lock:
            with self._conn:
                rows = self._conn.execute("SELECT endpoint, device FROM push_subscriptions "
                                          "WHERE device IS NOT NULL").fetchall()
                gone = [r["endpoint"] for r in rows if r["device"] not in keep]
                for endpoint in gone:
                    self._conn.execute("DELETE FROM push_subscriptions WHERE endpoint=?",
                                       (endpoint,))
        if gone:
            log.info("web push: %d subscription(s) of a removed relay device dropped", len(gone))
        return len(gone)

    def push_drop_stale(self, before: float) -> int:
        """Drop each subscription the app has not posted since `before`."""
        with self._lock:
            with self._conn:
                n = self._conn.execute(
                    "DELETE FROM push_subscriptions WHERE COALESCE(last_seen, created_at) < ?",
                    (float(before),)).rowcount
        if n:
            log.info("web push: %d subscription(s) not posted by the app for 30 days dropped", n)
        return n

    def push_count(self) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM push_subscriptions")
        return int(row["n"]) if row else 0

    def push_result(self, endpoint: str, ok: bool) -> None:
        """Record a delivery (last_ok, failures back to 0) or a failure."""
        with self._lock:
            with self._conn:
                if ok:
                    self._conn.execute("UPDATE push_subscriptions SET last_ok=?, failures=0 "
                                       "WHERE endpoint=?", (time.time(), endpoint))
                else:
                    self._conn.execute("UPDATE push_subscriptions SET failures=failures+1 "
                                       "WHERE endpoint=?", (endpoint,))

    def push_defer(self, tag: str, due_at: float, payload: str, urgency: str, *,
                   channel: str | None = None, seq: int | None = None) -> None:
        """Queue a push for `due_at`, replacing one queued under the same tag.
        With `channel` and `seq` it is the push of that message, which
        push_claim_due drops once the owner has read it."""
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "INSERT OR REPLACE INTO push_queue(tag, due_at, payload, urgency, created_at, "
                    "channel, seq) VALUES (?,?,?,?,?,?,?)",
                    (tag, float(due_at), payload, urgency, time.time(), channel,
                     int(seq) if seq is not None else None))

    def push_cancel(self, tag: str) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("DELETE FROM push_queue WHERE tag=?", (tag,))
            return cur.rowcount > 0

    def push_queued(self) -> list[dict]:
        return [dict(r) for r in self._all("SELECT * FROM push_queue ORDER BY due_at")]

    def push_claim_due(self, now: float) -> list[dict]:
        """Take the queued pushes due by `now` off the queue, in one
        transaction, so two processes never both send one. The push of a
        message the owner has read since (the channel's floor, its thread's
        read mark from any device, or a later message of the owner's in its
        thread, as `unread` counts) is dropped, not returned."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = [dict(r) for r in self._conn.execute(
                    "SELECT q.*, (q.seq IS NOT NULL AND (q.seq <= COALESCE((SELECT seq FROM "
                    "reads WHERE channel=q.channel), 0) OR q.seq <= COALESCE((SELECT r.seq FROM "
                    "thread_reads r JOIN messages m ON m.seq=q.seq WHERE r.channel=q.channel AND "
                    "r.thread_key=m.thread_key), 0) OR q.seq <= COALESCE((SELECT MAX(o.seq) FROM "
                    "messages m JOIN messages o ON o.channel=m.channel AND o.thread_key=m.thread_key "
                    "WHERE m.seq=q.seq AND o.author=? AND o.history=0), 0))) "
                    "AS seen FROM push_queue q WHERE q.due_at <= ? ORDER BY q.due_at",
                    (OWNER, now))]
                self._conn.execute("DELETE FROM push_queue WHERE due_at <= ?", (now,))
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
        out = [r for r in rows if not r.pop("seen")]
        if len(out) < len(rows):
            log.info("web push: %d queued push(es) for messages read since dropped",
                     len(rows) - len(out))
        return out

    def push_sent_within(self, key: str, since: float) -> bool:
        """True when a push was recorded under `key` (push_note) after
        `since`."""
        row = self._one("SELECT at FROM push_sent WHERE key=?", (key,))
        return bool(row and row["at"] is not None and float(row["at"]) > since)

    def push_note(self, key: str, at: float, keep_s: float = PUSH_SENT_KEEP_S) -> None:
        """Record a push under `key` at `at`; records older than keep_s go."""
        with self._lock:
            with self._conn:
                self._conn.execute("INSERT OR REPLACE INTO push_sent(key, at) VALUES (?,?)",
                                   (key, float(at)))
                self._conn.execute("DELETE FROM push_sent WHERE at < ?", (float(at) - keep_s,))

    def push_shown(self, endpoint: str, tag: str, title: str, at: float, body: str = "",
                   url: str = "", keep_s: float = PUSH_SHOWN_KEEP_S) -> None:
        """Record a push delivered to `endpoint` under `tag`: the title, the
        line and the address its notification shows and opens. One row per
        push, kept keep_s after its clear too (the record of what was
        shown); a row is owed a clear until `done_at` (push_seen,
        push_shown_take), and a newer push under its tag to the same browser
        replaces its notification, so it owes none either."""
        with self._lock:
            with self._conn:
                self._conn.execute("UPDATE push_shown SET done_at=? WHERE endpoint=? AND tag=? AND done_at IS NULL",
                                   (float(at), endpoint, tag))
                self._conn.execute(
                    "INSERT INTO push_shown(endpoint, tag, title, body, url, at) VALUES (?,?,?,?,?,?)",
                    (endpoint, tag, title, str(body or "")[:300], str(url or "")[:1000], float(at)))
                self._conn.execute("DELETE FROM push_shown WHERE at < ?", (float(at) - keep_s,))

    def pushes_shown(self, since: float = 0.0, limit: int = 200) -> list[dict]:
        """The pushes delivered since `since`, newest first: {"host" (the
        push service's), "tag", "title", "body", "url", "at", "done_at"}."""
        rows = self._all("SELECT endpoint, tag, title, body, url, at, done_at FROM push_shown WHERE at >= ? "
                         "ORDER BY at DESC, id DESC LIMIT ?", (float(since), int(limit)))
        out = []
        for r in rows:
            d = dict(r)
            d["host"] = urllib.parse.urlsplit(str(d.pop("endpoint") or "")).hostname or "?"
            out.append(d)
        return out

    def push_seen(self, endpoint: str, tag: str) -> bool:
        """The app showed the thread under `tag` in the browser of
        `endpoint`, and closed its notifications there: no clear, and no
        close (push_unclosed), is owed to it. True when a clear was."""
        with self._lock:
            with self._conn:
                cur = self._conn.execute("UPDATE push_shown SET done_at=? WHERE endpoint=? AND tag=? "
                                         "AND done_at IS NULL", (time.time(), endpoint, tag))
                self._conn.execute("DELETE FROM push_unclosed WHERE endpoint=? AND tag=?",
                                   (endpoint, tag))
            return cur.rowcount > 0

    def push_unclosed_add(self, endpoint: str, tag: str, at: float,
                          keep_s: float = web_push.UNCLOSED_KEEP_S,
                          cap: int = web_push.UNCLOSED_CAP) -> None:
        """Keep `tag` unclosed for the subscription of `endpoint`: no clear
        for it reached that browser (Apple's push service takes none; one
        past its budget is skipped), so its notification may still show.
        The next push to it carries the tag to close (web_push.Pusher
        .send_all), and the app's sweep takes it (push_unclosed_take). At
        most `cap` per subscription, the newest; records older than keep_s
        go, and a subscription's go with it (the push_unclosed_gone
        trigger). Nothing is kept for an endpoint that is no subscription."""
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "INSERT OR REPLACE INTO push_unclosed(endpoint, tag, at) SELECT ?, ?, ? "
                    "WHERE EXISTS (SELECT 1 FROM push_subscriptions WHERE endpoint=?)",
                    (endpoint, tag, float(at), endpoint))
                self._conn.execute("DELETE FROM push_unclosed WHERE at < ?",
                                   (float(at) - keep_s,))
                self._conn.execute(
                    "DELETE FROM push_unclosed WHERE endpoint=? AND tag NOT IN (SELECT tag FROM "
                    "push_unclosed WHERE endpoint=? ORDER BY at DESC LIMIT ?)",
                    (endpoint, endpoint, int(cap)))

    def push_unclosed(self, endpoint: str, limit: int,
                      keep_s: float = web_push.UNCLOSED_KEEP_S) -> list[str]:
        """The tags unclosed for the subscription of `endpoint`, newest
        first, at most `limit`, none older than keep_s."""
        rows = self._all("SELECT tag FROM push_unclosed WHERE endpoint=? AND at >= ? "
                         "ORDER BY at DESC LIMIT ?",
                         (endpoint, time.time() - keep_s, int(limit)))
        return [r["tag"] for r in rows]

    def push_unclosed_drop(self, endpoint: str, tags: list[str]) -> int:
        """Drop the unclosed records of `tags` for `endpoint` (a push that
        carried them, or a newer push under one of them, was accepted);
        the number dropped."""
        with self._lock:
            with self._conn:
                return sum(self._conn.execute(
                    "DELETE FROM push_unclosed WHERE endpoint=? AND tag=?",
                    (endpoint, tag)).rowcount for tag in set(tags))

    def push_unclosed_take(self, endpoint: str,
                           keep_s: float = web_push.UNCLOSED_KEEP_S) -> list[str]:
        """Take every tag unclosed for `endpoint`, in one transaction,
        newest first: the app's sweep closes them in that browser."""
        with self._lock:
            with self._conn:
                rows = self._conn.execute(
                    "SELECT tag FROM push_unclosed WHERE endpoint=? AND at >= ? ORDER BY at DESC",
                    (endpoint, time.time() - keep_s)).fetchall()
                self._conn.execute("DELETE FROM push_unclosed WHERE endpoint=?", (endpoint,))
        return [r["tag"] for r in rows]

    def push_shown_open(self, endpoint: str, tag: str) -> bool:
        """True while the browser of `endpoint` is owed a clear for `tag`: a
        push under it went there since the thread was last cleared."""
        return self._one("SELECT 1 FROM push_shown WHERE endpoint=? AND tag=? AND done_at IS NULL "
                         "LIMIT 1", (endpoint, tag)) is not None

    def push_shown_take(self, tag: str, endpoint: str = "") -> list[dict]:
        """Take the clears owed under `tag`, in one transaction: the
        subscriptions a push under it went to since the thread was last
        cleared, each {"endpoint", "title", "at"} (its newest push); one
        whose subscription is gone is not returned. With `endpoint`, that
        subscription's alone. The records stay, done (push_shown)."""
        with self._lock:
            with self._conn:
                rows = [dict(r) for r in self._conn.execute(
                    "SELECT s.endpoint, s.title, s.at FROM push_shown s JOIN push_subscriptions p "
                    "ON p.endpoint = s.endpoint WHERE s.tag=? AND ? IN ('', s.endpoint) "
                    "AND s.done_at IS NULL ORDER BY s.at", (tag, endpoint))]
                self._conn.execute("UPDATE push_shown SET done_at=? WHERE tag=? AND ? IN ('', endpoint) "
                                   "AND done_at IS NULL", (time.time(), tag, endpoint))
        newest = {r["endpoint"]: r for r in rows}
        return sorted(newest.values(), key=lambda r: r["at"])

    def alert_note(self, tag: str, fp: str, at: float, keep_s: float = PUSH_SENT_KEEP_S) -> None:
        """Record the text (its fingerprint) an alert's push under `tag`
        shows, now or at `at`; records older than keep_s go."""
        with self._lock:
            with self._conn:
                self._conn.execute("INSERT OR REPLACE INTO push_alert(tag, fp, at) VALUES (?,?,?)",
                                   (tag, fp, float(at)))
                self._conn.execute("DELETE FROM push_alert WHERE at < ?", (float(at) - keep_s,))

    def alerts_shown(self) -> list[tuple[str, str]]:
        """(tag, fingerprint) of each alert whose push reached a browser
        that is still owed a clear for it (push_shown), oldest first."""
        rows = self._all("SELECT a.tag, a.fp FROM push_alert a WHERE EXISTS (SELECT 1 FROM "
                         "push_shown s WHERE s.tag = a.tag AND s.done_at IS NULL) ORDER BY a.at")
        return [(r["tag"], r["fp"]) for r in rows]

    def bot_texts(self, channel: str, thread_key: str, limit: int) -> list[str]:
        """The text of the bot's newest live messages in a thread, at most
        `limit`, newest first."""
        rows = self._all("SELECT text FROM messages WHERE channel=? AND thread_key=? AND author=? "
                         "AND kind='message' AND history=0 ORDER BY seq DESC LIMIT ?",
                         (channel, thread_key, BOT, int(limit)))
        return [r["text"] or "" for r in rows]

    def linked_card_at(self, channel: str, thread_key: str) -> float | None:
        """When the newest live card this conversation asked for in another
        thread was posted (card_link; a card the owner settled since is a
        status row and counts too); None when it links to none."""
        row = self._one(
            "SELECT MAX(m.posted_at) AS t FROM card_link l JOIN messages m ON m.id = l.card_id "
            "AND (l.card_channel = '' OR m.channel = l.card_channel) WHERE l.channel=? AND "
            "l.thread_key=? AND m.kind IN ('card', 'status') AND m.history=0 AND "
            "NOT (m.channel = l.channel AND m.thread_key = l.thread_key)", (channel, thread_key))
        return float(row["t"]) if row and row["t"] is not None else None

    def push_clear_slot(self, endpoint: str, now: float, gap_s: float, day_cap: int) -> str:
        """Take a clear's slot for `endpoint` at `now`: "" when it may go (and
        it is recorded), "gap" when one went in the last gap_s seconds, "cap"
        when day_cap went in the last day."""
        with self._lock:
            with self._conn:
                self._conn.execute("DELETE FROM push_clears WHERE at < ?",
                                   (float(now) - PUSH_CLEARS_KEEP_S,))
                row = self._conn.execute(
                    "SELECT COUNT(*) AS n, MAX(at) AS last FROM push_clears WHERE endpoint=?",
                    (endpoint,)).fetchone()
                if row["last"] is not None and float(row["last"]) > float(now) - gap_s:
                    return "gap"
                if int(row["n"] or 0) >= int(day_cap):
                    return "cap"
                self._conn.execute("INSERT INTO push_clears(endpoint, at) VALUES (?,?)",
                                   (endpoint, float(now)))
        return ""

    def bot_repeat(self, channel: str, thread_key: str, text: str,
                   since: float) -> dict | None:
        """The bot's newest message in the thread whose text is exactly
        `text`, posted at or after `since` and after the owner's newest
        message there and not removed; None when there is none."""
        row = self._one(
            "SELECT * FROM messages WHERE channel=? AND thread_key=? AND author=? "
            "AND kind='message' AND text=? AND posted_at>=? AND deleted_at IS NULL "
            "AND seq > COALESCE((SELECT MAX(seq) FROM messages WHERE channel=? "
            "AND thread_key=? AND author=?), 0) ORDER BY seq DESC LIMIT 1",
            (channel, thread_key, BOT, text, float(since), channel, thread_key, OWNER))
        return self._msg_json(row) if row else None

    def owner_turn(self, channel: str, thread_key: str,
                   before_seq: int) -> tuple[int | None, list[dict]]:
        """(the seq of the owner's newest message in the thread before
        `before_seq`, or None when the owner never wrote there; the bot's
        rows after it and before `before_seq`, oldest first, at most 50,
        each {"id", "kind", "text"})."""
        row = self._one("SELECT MAX(seq) AS s FROM messages WHERE channel=? AND thread_key=? "
                        "AND author=? AND seq < ?", (channel, thread_key, OWNER, int(before_seq)))
        if not row or row["s"] is None:
            return None, []
        owner_seq = int(row["s"])
        rows = self._all("SELECT id, kind, text FROM messages WHERE channel=? AND thread_key=? "
                         "AND author=? AND seq > ? AND seq < ? ORDER BY seq LIMIT 50",
                         (channel, thread_key, BOT, owner_seq, int(before_seq)))
        return owner_seq, [dict(r) for r in rows]

    # scheduled posts (chat.direct.schedule_direct on the web chat alone)

    def post_defer(self, channel: str, text: str, due_at: float) -> int:
        """Queue the bot's post of `text` in `channel` for `due_at`; its id."""
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT INTO scheduled_posts(channel, text, due_at, created_at) "
                    "VALUES (?,?,?,?)", (channel, text, float(due_at), time.time()))
            return int(cur.lastrowid)

    def post_cancel(self, post_id: int) -> bool:
        """Drop a scheduled post; False when it is gone (posted or dropped)."""
        with self._lock:
            with self._conn:
                cur = self._conn.execute("DELETE FROM scheduled_posts WHERE id=?",
                                         (int(post_id),))
            return cur.rowcount > 0

    def posts_queued(self) -> list[dict]:
        return [dict(r) for r in
                self._all("SELECT * FROM scheduled_posts ORDER BY due_at, id")]

    def post_claim_due(self, now: float) -> list[dict]:
        """Take the scheduled posts due by `now` off the queue in one
        transaction, so two processes never both post one. A plain read
        comes first: the bot asks every tail_s seconds."""
        if self._one("SELECT 1 FROM scheduled_posts WHERE due_at <= ? LIMIT 1",
                     (now,)) is None:
            return []
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = [dict(r) for r in self._conn.execute(
                    "SELECT * FROM scheduled_posts WHERE due_at <= ? ORDER BY due_at, id",
                    (now,))]
                self._conn.execute("DELETE FROM scheduled_posts WHERE due_at <= ?", (now,))
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            return rows


class _HttpError(Exception):
    def __init__(self, status: int, message: str, hint: str = "", extra: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.hint = hint   # a second key in the JSON body, when there is a way forward
        self.extra = extra or {}   # more keys for the app (the passkey request of a send)


# The composite's hook: called with the owner's InboundMessage or
# ActionEvent, or with "rename" or "archive" and the room's keywords.
Inbound = Callable[..., Any]


class WebFrontend(ChatFrontend):
    """The bot's own web chat: the store, the HTTP API and the event stream."""

    name = "web"
    # Action requests (the DM) takes button presses only (_reroute).
    dm_takes_text = False
    capabilities = frozenset({"buttons", "select", "files", "private_rooms", "reactions"})
    limits = Limits(20000, 20000, 200, 0)

    # The LLM writes the Markdown the web app renders; the frontend also
    # converts the core's Slack-style marks (*bold*, <url|text>) on the way
    # out, so both reach the owner as formatted text. "platform" reads as an
    # adjective in the prompts ("a real-time {platform} message").
    PROMPT_STRINGS = {
        "platform": f"{_names.product()} web chat",
        "format_rule_main": ("Format in Markdown: **bold**, _italic_, [text](url) links, "
                             "`code`, - lists, :emoji_shortcodes: (not unicode emoji)."),
        "format_rule_reply": (f"Your reply is posted to a thread in the {_names.product()} web chat. "
                              "Write Markdown: **bold**, _italic_, [text](url) links."),
        "confirm_location": "the Send button is on its card on Home",
        "confirm_sentence": ("The bot posts a :lock: confirmation card with Send and Cancel "
                             "buttons itself, as the user's setting says: under your reply in "
                             "this thread, or as an item on Home (the user's DM on this web "
                             "chat) with its own one-line pointer here; never write where the "
                             "card or its buttons are."),
        # The place where every card waits, as a sentence names it ("is in
        # your list on Home"); Slack's is "your DM".
        "card_place": _ts.CARD_PLACE,
        "history_note": "",
        "room_word": "room",
        "continuation_header": "Continuing the web chat thread:",
        "output_only": "Your text output is posted to the web chat automatically.",
        "output_only_resume": ("Output ONLY the reply text (Markdown: **bold**, _italic_, "
                               ":emoji_shortcodes:)."),
        "format_rule_closing": (
            "Formatting: Markdown, **bold** (double asterisks), _italic_ (underscore), "
            "[text](url) links.\n"
            "Use emoji shortcodes (:white_check_mark:, :email:) not unicode emoji."),
        "confirm_sentence_wrapped": (
            "buttons themselves are posted on a card by the bot, under your reply or on\n"
            "Home with its pointer here: never write where the card is."),
    }

    def __init__(self, cfg: dict | None = None, *, store_path: str | Path,
                 webui_dir: str | Path | None = None, writer_only: bool = False,
                 trusted_config: bool = False,
                 untrusted_roots: tuple[str | Path, ...] = (),
                 resident_user: str = "") -> None:
        super().__init__()
        # The assistant's account: over loopback TCP the login header counts
        # on more daemon releases once this account provably cannot use
        # tailscaled's local API (tailnet_source.resident_blocked).
        self.resident_user = str(resident_user or "")
        self._blocked_seen: tuple[float, bool] = (0.0, False)
        self._unix_server: _UnixServer | None = None
        self._unix_thread: threading.Thread | None = None
        # A command-line sender's copy: start() opens the store and serves
        # nothing; the bot's tail thread hands its events to the streams.
        self.writer_only = bool(writer_only)
        # True only when `cfg` came from the owner-private chat block: the
        # server serves nothing otherwise (start()).
        self.trusted_config = bool(trusted_config)
        # Trees the store and the pairing token must lie outside (the
        # resident's), checked by start().
        self.untrusted_roots = tuple(Path(r) for r in untrusted_roots if r)
        # Why start() refused to serve; None while it serves or before.
        self.refused: str | None = None
        cfg = dict(cfg or {})
        self.cfg = cfg
        self.bind = str(cfg.get("bind") or DEFAULT_BIND)
        port = cfg.get("port")
        self.port = int(port) if port not in (None, "") else DEFAULT_PORT
        self.base_path = _norm_base(cfg.get("base_path"))
        self.public_url = str(cfg.get("public_url") or "").rstrip("/")
        self.tailscale_login = str(cfg.get("tailscale_login") or "").strip()
        trust = cfg.get("trust_tailscale_header", True)
        # The owner may turn the identity header off; the cookie then is
        # the only sign-in.
        self.trust_tailscale_header = trust is not False and str(trust).strip().lower() not in (
            "false", "0", "no", "off", "")
        self.store_path = Path(store_path)
        # The Unix socket tailscale serve may reach the chat on: Linux only,
        # beside the store unless the block names another path; "" turns it
        # off (tailnet_source, docs/security-model.md, Web chat).
        sock = cfg.get("unix_socket")
        if not (sys.platform.startswith("linux") and hasattr(socket, "SO_PEERCRED")):
            self.unix_path = ""
        elif sock is None:
            self.unix_path = str(self.store_path.parent / UNIX_SOCKET_FILE)
        else:
            self.unix_path = str(sock or "").strip()
        # The header over loopback TCP: "auto" stops taking it once tailscale
        # serve reaches the chat on its Unix socket; "on" keeps it (the
        # owner's opt-in); "off" never takes it.
        tcp = cfg.get("tailscale_header_tcp", "auto")
        tcp = str(tcp).strip().lower() if not isinstance(tcp, bool) else ("on" if tcp else "off")
        self.tcp_header = {"true": "on", "yes": "on", "1": "on", "false": "off", "no": "off",
                           "0": "off"}.get(tcp, tcp if tcp in TCP_HEADER_MODES else "auto")
        self.pair_token_file = Path(cfg.get("pair_token_file")
                                    or self.store_path.parent / PAIR_FILE)
        self.webui_dir = Path(webui_dir) if webui_dir else WEBUI_DIR
        self.push_subject = str(cfg.get("push_subject") or "").strip() or web_push.DEFAULT_SUBJECT
        # Which bot posts push (web_push_policy): the web block's `notify_push`.
        self.push_settings = web_push_policy.Settings.from_config(cfg.get("notify_push"))
        # When the owner's quiet hours end (a Unix time), None outside them;
        # the host sets it (chat.load_frontend). Without it nothing waits.
        self.quiet_until: Callable[[], float | None] | None = None
        self.peer_connections = _peer_cap(cfg.get("peer_connections"))
        self.owner_id = OWNER
        self.bot_user_id = BOT
        self._main_channel = MAIN_ID
        self.main_channel_name = MAIN_NAME
        # The scheduling channel, on unless the block says `"sched": false`.
        self.sched_on = sched_enabled(cfg)
        # Shadow mode: the composite takes the owner's web input here
        # (docs/webchat.md); None dispatches it through self.registry.
        self.inbound: Inbound | None = None
        # Shadow mode: the composite's answer to "which channel is the EA
        # channel", the primary's own id; None outside shadow mode.
        self.main_of: Callable[[], str] | None = None
        # The owner's sends by nonce, for a retry after a lost answer: the
        # same message is taken once (NONCE_TTL_S).
        self._nonces: dict[str, tuple[float, dict]] = {}
        self.notice: Callable[[str], None] | None = None
        self.ping_s = PING_S
        self.tail_s = TAIL_S
        # Seconds the server loop waits between shutdown checks, and the
        # pause after a wrong pairing token; tests shorten both.
        self.poll_s = 0.5
        self.pair_delay_s = 0.5
        self._store: WebStore | None = None
        self._store_lock = threading.Lock()
        self._push: web_push.Pusher | None = None
        self._life_lock = threading.Lock()
        self._dispatch_lock = threading.Lock()
        # The repeat check and the insert of a bot post, as one step (post).
        self._post_lock = threading.Lock()
        # trigger -> {"at", "view", "ready"}: the windows card buttons opened
        self._modals: dict[str, dict] = {}
        self._modals_lock = threading.Lock()
        self._rooms_lock = threading.Lock()
        # One pairing attempt at a time, so the pause after a wrong token
        # bounds the rate of guesses.
        self._pair_lock = threading.Lock()
        # When the last wrong one-time codes came (monotonic), how many came
        # since this start, and when the pairing log last counted them.
        self._pair_fails: collections.deque = collections.deque(maxlen=PAIR_FAIL_NOTICE)
        self._pair_fail_total = 0
        self._pair_fails_logged: float | None = None
        # One writer of the pairing log at a time, its rotation included; and
        # when it last took a line for a pairing link in the owner's words.
        self._pair_log_lock = threading.Lock()
        self._pair_link_logged: float | None = None
        self._short_token_logged = ""
        self._owner_ids_lock = threading.Lock()
        self._owner_ids: tuple[tuple, frozenset] | None = None
        self._stop = threading.Event()
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._tail: threading.Thread | None = None
        # The relay client (relay_client.RelayClient) while it runs.
        self.relay: Any = None
        # Settings screens the host serves at /api/settings/<name>: each
        # an object with get() -> dict and save(body) -> dict, whose
        # ValueError refuses the body.
        self.settings_pages: dict[str, Any] = {}
        # The host's hook for the addresses the owner's passkeys for Send are
        # for (origins), which /api/me carries with the app at each one.
        self.passkey_origins: Callable[[], list] | None = None
        # The host's hook for a tap that needs the owner's device to sign
        # (a send, with a passkey installed for the Graph gate):
        # proof(event, the device's answer or None) is None when the tap
        # goes on, {"ask": the request to sign}, {"grant": keys for the
        # app to keep, the tap goes on} or {"ended": True} (the day pass
        # the app sent is over); a refusal is a ValueError with the reason.
        self.proof: Callable[[ActionEvent, Any], dict | None] | None = None
        # Whether the host opens project rooms (a callable the host sets;
        # None means it does). /api/me says so, and the app shows its New
        # room button only then.
        self.rooms_enabled: Any = None
        # Whether Claude is set up on the computer (a callable the host sets;
        # None means it is). /api/me says so, and the app shows a
        # conversation's Claude button only then.
        self.claude_set_up: Any = None
        # Whether the owner's debug mode is on (a callable the host sets;
        # None means it is). While it is off, /api/channels marks each
        # diagnostic channel `hidden` and the app leaves it out of the drawer.
        self.debug_on: Any = None
        # The names the owner gave conversations (`name this conversation`):
        # a callable the host sets that answers {thread key: name}. The
        # thread rows carry them as their titles (named()).
        self.conversation_names: Callable[[], dict] | None = None
        # The host's view of each request (docs/webchat.md, Action requests):
        # given the items ({"id", "card"}), {id: {"project", "due", "starts"}},
        # read from the ledger, the project store and the staged event. A
        # host without one, or one that fails, gives the blocks no project
        # and no deadline.
        self.request_context: Callable[[list[dict]], dict] | None = None
        # The project rooms (docs/webchat.md, Home beside the conversation):
        # a callable the host sets that answers {room id: {"id", "name"}},
        # each room's project; /api/channels carries it on the room's row,
        # and the app narrows Home to it. None: no row says its project.
        self.room_projects: Callable[[], dict] | None = None
        # The project room a new topic's words name (the host's own pack
        # match): a callable the host sets, given the text, that answers
        # {"channel", "project", "name"} or None. The answer to a new topic
        # in the EA channel carries it as `suggest`, and the app offers
        # "Move this to <project>" under the reply; nothing moves by itself.
        self.project_hint: Callable[[str], dict | None] | None = None
        # The owner opened a thread (the read route): the host's own note of
        # it, as (channel, thread key); a failure is logged, the read stands.
        self.thread_opened: Callable[[str, str], Any] | None = None
        self.cancel_turn: Callable[[str, str, str], bool] | None = None
        # The status light (docs/webchat.md, Status light): an object the
        # host sets before start(), with summary() -> dict (the level, the
        # conditions in plain words and what cleared), details(id) -> dict
        # or None (the technical detail and log lines of one condition),
        # mark_read(id) -> dict or None (a notice the owner read; the new
        # summary) and tick() (on a thread of its own every
        # LIGHT_TICK_S seconds: it reads the sources and tells the apps).
        # None: no light, and /api/status answers 404.
        self.light: Any = None
        self._light_thread: threading.Thread | None = None
        # Home (docs/webchat.md, Today): an object the host sets before
        # start(), with payload(device_zone) -> dict (Today as the app draws
        # it) and tick() (on a thread of its own every HOME_TICK_S seconds:
        # it reads the sources and tells the apps through home_changed()).
        # None: no Home, and /api/home answers 404.
        self.home: Any = None
        self._home_thread: threading.Thread | None = None
        self.html_csp = self._html_csp()
        # The app's signed bundle (web_bundle.Bundle) once start() signed it.
        self._bundle: web_bundle.Bundle | None = None
        self._bundle_lock = threading.Lock()
        self._bundle_warned: set = set()
        self._own_sign_key: bytes | None = None
        self.bundle_check_s = BUNDLE_CHECK_S
        # The state of each conversation (thread_state.ThreadStates), once the
        # host enables it; start() runs it beside the server.
        self.thread_states: _ts.ThreadStates | None = None
        self._labels_lock = threading.Lock()

    @property
    def one_list(self) -> bool:  # type: ignore[override]
        """One list (docs/webchat.md, Home): each card that waits for a tap
        is a Home item, and what needs the owner is part of Home. On while
        Home runs, whatever the web block's `home` says: its
        `"one_list": false` (the old In Action requests, a list the app no
        longer has) keeps its cards gathered in the DM, which Home lists:
        On Home (home_screen.card_place). Never in shadow mode, where the
        primary's DM holds the cards."""
        return self.home is not None and self.inbound is None

    @property
    def cards_in_thread(self) -> bool:  # type: ignore[override]
        """Where you answer: in the conversation (docs/webchat.md, Home,
        "Where you answer"). A card a conversation asked for is posted in
        that conversation under the reply, and Home's item links to it there.
        On with one list and the web block's `home.cards` "thread", or with
        no `cards` where the store's default is "thread" (cards_default: a
        new install; home_screen.card_place is the same rule); never in
        shadow mode, where one list is off."""
        if not self.one_list:
            return False
        block = self.cfg.get("home") if isinstance(self.cfg, dict) else None
        block = block if isinstance(block, dict) else {}
        if block.get("cards") in ("thread", "dm"):
            return block["cards"] == "thread"
        if block.get("one_list") is False:  # the old In Action requests: gathered, On Home
            return False
        return self.cards_default() == "thread"

    def cards_default(self) -> str:
        """The store's default for Where you answer (WebStore.cards_default);
        "dm" before the store is open."""
        store = getattr(self, "_store", None)
        try:
            return store.cards_default() if store is not None else "dm"
        except sqlite3.Error:
            return "dm"

    def rooms_on(self) -> bool:
        """The host's answer to "does this install open project rooms";
        True when the host set no rooms_enabled or its answer failed."""
        if self.rooms_enabled is None:
            return True
        try:
            return bool(self.rooms_enabled())
        except Exception:
            return True

    def claude_on(self) -> bool:
        """The host's answer to "is Claude set up on this computer"; True
        when the host set no claude_set_up or its answer failed."""
        if self.claude_set_up is None:
            return True
        try:
            return bool(self.claude_set_up())
        except Exception:
            return True

    def tagging(self, tag: str):
        """The posts this thread makes inside it carry `tag` (module
        tagging())."""
        return tagging(tag)

    def quietly(self):
        """The posts and cards this thread makes inside it push nothing
        (module quietly())."""
        return quietly()

    @contextlib.contextmanager
    def one_push(self, text_for: Callable[[int], str]):
        """The new cards this thread posts inside it push once, at its end:
        one card its own push; more, one push under CARDS_PUSH_TITLE whose
        line is `text_for(n)` ("4 replies wait for you."), which opens the
        last one posted (the list's top) and goes under its thread's tag."""
        before = getattr(_PUSH_HOLD, "batch", None)
        held: list = []
        _PUSH_HOLD.batch = held
        try:
            yield
        finally:
            _PUSH_HOLD.batch = before
            if len(held) == 1:
                self._card_notify(*held[0])
            elif held:
                row = held[-1][0]
                try:
                    line = str(text_for(len(held)) or "")
                except Exception:
                    log.exception("web chat: the line of a batch's push failed")
                    line = ""
                self.notify(CARDS_PUSH_TITLE, line or f"{len(held)} requests wait for you.",
                            self._permalink(row["channel"], row["thread_key"], row["id"]),
                            self._push_tag(row), urgency="high", wait=self.writer_only, seq=row["seq"])

    def lines_tagged(self, channel: str, thread_key: str, tag: str) -> list[dict]:
        """The bot's text lines in the thread that carry `tag`, oldest
        first: {"id", "seq", "text"}."""
        channel = self._canon(channel)
        return [dict(r) for r in self.store._all(
            "SELECT m.id, m.seq, m.text FROM messages m JOIN message_tags t ON t.channel = m.channel "
            "AND t.id = m.id WHERE m.channel=? AND m.thread_key=? AND t.tag=? AND m.author=? AND "
            "m.kind='message' AND m.deleted_at IS NULL ORDER BY m.seq", (channel, thread_key, tag, BOT))]

    def requests(self, limit: int = REQUESTS_LIMIT) -> dict:
        """Action requests as blocks (GET /api/requests): the store's items
        (WebStore.requests) of the DM, each with its folded words
        (action_requests.block), its `project` (the host's, else the project
        of the room its conversation is in, else that room's name) and its urgency (action_requests.urgency, from the
        host's deadline and event start), and a case card's `briefing` (the
        host's, plain text); waiting ones by urgency, then newest first.
        {"waiting": [], "done": [], "as_of"} with no DM."""
        dm = next((c["id"] for c in self.store.channels() if c["kind"] == "dm"), "")
        if not dm:
            return {"waiting": [], "done": [], "as_of": self.store.max_event_seq()}
        out = self.store.requests(dm, limit)
        items = out["waiting"] + out["done"]
        ctx: dict = {}
        if self.request_context is not None and items:
            try:
                got = self.request_context([{"id": j["id"], "card": j.get("card")} for j in items])
                ctx = got if isinstance(got, dict) else {}
            except Exception as e:
                log.warning("web chat: the requests' context could not be read: %s", e)
        now = time.time()
        rooms = getattr(self, "projects_of_rooms", None)
        projects = rooms() if items and callable(rooms) else {}
        for j in items:
            mine = ctx.get(j["id"]) if isinstance(ctx.get(j["id"]), dict) else {}
            j.update(_requests.block(j))
            j.update(_requests.urgency(j, j["waiting"], mine, now))
            origin = j.get("origin") or j.get("place") or {}
            # a project room's project by its name, else the room's own name
            room = ((projects.get(str(origin.get("channel") or "")) or {}).get("name")
                    or str(origin.get("name") or "").removeprefix("ea-")) if origin.get("kind") == "room" else ""
            j["project"] = card_text.short(str(mine.get("project") or room), 60)
            brief = mine.get("briefing")
            if isinstance(brief, dict) and isinstance(brief.get("text"), str) and brief["text"].strip():
                # a case's briefing (the host's), shown above its card as plain text
                j["briefing"] = {"text": brief["text"][:BRIEFING_CHARS],
                                 **{k: brief[k] for k in ("by", "at", "stale") if brief.get(k) is not None}}
        out["waiting"] = _requests.order(out["waiting"])
        return out

    def named(self, rows: list[dict], field: str = "title") -> list[dict]:
        """The rows, each with the name the owner gave its conversation in
        `field` (a thread row's `title`, a search hit's `thread_title`) where
        the host names one; a host whose names fail names none. A name is
        text from the resident's registry: one line of 120 characters at
        most, shown as text."""
        try:
            names = self.conversation_names() if self.conversation_names else {}
        except Exception as e:
            log.warning("web chat: conversation names failed: %s", e)
            names = {}
        for r in rows:
            name = names.get(r.get("thread_key")) if isinstance(names, dict) else None
            if isinstance(name, str) and name.strip():
                r[field] = " ".join(name.split())[:120]
        return rows

    def find(self, query: str, limit: int = FIND_LIMIT, zone: str = "") -> dict:
        """GET /api/find (docs/webchat.md, Find or ask): what the words
        name among the owner's to-dos and the people on them (the host's,
        Home.findables), the conversations by their names, and the
        messages by their text. {"states", "items", "people",
        "conversations", "messages"}: each kind is {"rows", "n"} (the best
        `limit` rows and how many fit), ranked by find.rank; the messages
        are search()'s hits. `states` are the state words taken as a
        filter; when they leave nothing, they are read as words to find.
        A diagnostic channel's rows are left out, in any mode."""
        hidden = self.diagnostic_channels()
        now = time.monotonic()
        seq = self.store.max_event_seq()
        kept = getattr(self, "_find_titles", None)
        if kept is None or kept[0] != seq or now - kept[1] > FIND_TITLES_S:
            kept = self._find_titles = (seq, now, self.store.thread_titles())
        talks = self.named([dict(r, kind="conversation") for r in kept[2] if r["channel"] not in hidden])
        things: list[dict] = []
        finder = getattr(self.home, "findables", None)
        if callable(finder):
            try:
                things = [r for r in finder(zone) or [] if isinstance(r, dict)]
            except Exception as e:
                log.warning("web chat: the to-dos could not be read for Find: %s", e)

        def answer(terms: list[str], states: list[str]) -> dict:
            out = {"states": states,
                   "items": _find.rank(terms, states, [r for r in things if r.get("kind") == "item"], limit),
                   "people": _find.rank(terms, [], [] if states else
                                        [r for r in things if r.get("kind") == "person"], limit),
                   "conversations": _find.rank(terms, [], [] if states else talks, limit)}
            hits = [] if states or not terms else [
                h for h in self.named(self.store.search(" ".join(terms), None, SEARCH_CAP), "thread_title")
                if h["channel"] not in hidden]
            out["messages"] = {"rows": hits[:limit], "n": len(hits)}
            return out
        terms, states = _find.parse(query)
        out = answer(terms, states)
        if states and not out["items"]["n"]:
            out = answer(_find.words(query), [])
        return out

    @classmethod
    def from_config(cls, cfg: dict | None, *, store_path: str | Path | None = None,
                    webui_dir: str | Path | None = None,
                    writer_only: bool = False, trusted_config: bool = False,
                    untrusted_roots: tuple[str | Path, ...] = (),
                    resident_user: str = "") -> WebFrontend:
        """Build one from the chat block's `web` section. The store is
        `store_path`, else the block's `store_path`; ChatError with
        neither. `writer_only` is a command-line sender's copy;
        `trusted_config` and `untrusted_roots` are start()'s checks;
        `resident_user` is the assistant's account."""
        cfg = dict(cfg or {})
        path = store_path or cfg.get("store_path")
        if not path:
            raise ChatError("web chat: no store path")
        return cls(cfg, store_path=path, webui_dir=webui_dir, writer_only=writer_only,
                   trusted_config=trusted_config, untrusted_roots=untrusted_roots,
                   resident_user=resident_user)

    def enable_thread_state(self, *, ledger: _ts.Ledger | None = None,
                            model: _ts.Model | None = None, **kw: Any) -> _ts.ThreadStates:
        """Judge the state of each conversation (docs/webchat-state.md) from
        start() on: the rules at once on every change, and the tick. The
        host gives the linked ledger rows and the model call; without them
        the rules alone set the state. The nudge posts into this store
        (`_post_nudge`); the host may pass `quiet`, its quiet-hours check.
        Call it before start()."""
        kw.setdefault("nudge", self._post_nudge)
        self.thread_states = _ts.ThreadStates(lambda: self.store, ledger=ledger, model=model,
                                              devices=self._relay_devices, **kw)
        return self.thread_states

    def _post_nudge(self, channel: str, thread_key: str, text: str) -> dict | None:
        """The "Still need this?" line, as the bot, in this store alone: in
        shadow mode the primary's thread is left as it is. No push: the
        line waits for the owner's next look."""
        return self.store.post_nudge(channel, thread_key, self._out(text))

    def _relay_devices(self) -> list[dict] | None:
        """The relay's device rows for the new-device rule; None when no
        relay runs (the rule then waits)."""
        relay = self.relay
        return relay.devices() if relay is not None else None

    def web_set_state(self, channel: str, thread_key: str, state: str, *,
                      tap: bool = True) -> dict:
        """The owner's override: `state` (done, needs_you or waiting) on the
        thread, by the owner, until a new message lands in it. A thread
        marked done clears its notifications everywhere (_clear_thread).
        The answer is the thread's row as the threads route gives it, with
        `channel_name`. `tap` False leaves the host's observer out: a host
        button that already wrote what the tap would write back (the bot's
        Not done on a quick close) sets the state alone."""
        if state not in _ts.SETTABLE:
            raise _HttpError(400, "state is done, needs_you or waiting")
        if self.store.channel(channel) is None:
            raise _HttpError(404, "no such channel")
        key = self.store.thread_of(channel, thread_key)
        newest = self.store.newest_seq(channel, key) if key else None
        if not key or newest is None:
            raise _HttpError(404, "no such thread")
        before = self.store.thread_state(channel, key) or {}
        row = self.store.set_thread_state(channel, key, state, "owner",
                                          _ts.OWNER_REASONS[state], judged_seq=newest)
        self._label(row, before)
        if state == "done":
            self._clear_thread(channel, key, "marking the thread done")
        if self.thread_states is not None and tap:
            # The host hears the tap too (closure labels, the ledger write-back).
            self.thread_states.owner_tap(channel, key, row, before)
        return self.store.thread_row(channel, key) or row

    def _label(self, row: dict, before: dict) -> None:
        """One line per override in the labels file beside the store (the
        owner-private dir), so the model step can be scored later: when,
        the thread, the owner's state, the state and `by` it replaced and
        the thread's length. Never any text. A failed write is logged and
        the override stands."""
        n = self.store._one("SELECT COUNT(*) AS n FROM messages WHERE channel=? AND thread_key=?",
                            (row["channel"], row["thread_key"]))
        line = {"at": row["at"], "channel": row["channel"], "thread_key": row["thread_key"],
                "state": row["state"], "previous_state": before.get("state") or "none",
                "previous_by": before.get("by"), "message_count": int(n["n"]) if n else 0}
        path = self.store_path.parent / LABELS_FILE
        try:
            with self._labels_lock:
                fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(line, sort_keys=True) + "\n")
        except OSError as e:
            log.warning("web chat: the override was not recorded in %s: %s", LABELS_FILE, e)

    @property
    def sched_channel(self) -> str:
        """The scheduling channel's id: `sched` when the web chat runs
        alone with the channel on, "" when it is off or a composite drives
        this frontend (shadow mode, where the composite gives the
        primary's)."""
        return SCHED_ID if self.sched_on and self.inbound is None else ""

    @property
    def store(self) -> WebStore:
        with self._store_lock:
            if self._store is None:
                self._store = WebStore(self.store_path)
                self._store.on_owner = self._owner_wrote
                self._store.gated_only = lambda: self.one_list
            return self._store

    @property
    def push(self) -> web_push.Pusher:
        """The Web Push sender; its VAPID key sits beside the store."""
        store = self.store
        with self._store_lock:
            if self._push is None:
                self._push = web_push.Pusher(store, self.store_path.parent / web_push.KEY_FILE,
                                             subject=self.push_subject, pair_hash=self.pair_hash,
                                             devices=self._relay_device_ids)
            return self._push

    # lifecycle

    def start(self) -> None:
        """Open the store, make the standalone channels (unless a composite
        drives this frontend), write the pairing token if there is none,
        serve HTTP on a daemon thread and tail the event log on another.
        Writer-only, open the store and nothing else. Idempotent.

        It serves only a trusted chat block, a private store directory and
        a private pairing token outside the resident's tree (the module
        docstring). Otherwise it sets `refused` and logs why; standalone
        (no `inbound`) it also raises ChatError, since there is no primary
        to run on."""
        with self._life_lock:
            if self.writer_only:
                _ = self.store
                return
            if self._server is not None:
                return
            # The paths are checked before anything is written there.
            why = self._config_refusal() or self._place_refusal()
            store = None if why else self.store
            if store is not None:
                why = self._store_refusal()
            if store is not None and not why:
                self._ensure_pair_token()
                why = self._token_refusal()
            if why:
                self.refused = why
                log.error("web chat: not serving: %s", why)
                if self.inbound is None:
                    raise ChatError(f"web chat: not serving: {why}")
                return
            self.refused = None
            # A code made before this start ends here: nothing says how long
            # the server was down, or what the clocks did meanwhile.
            if store.burn_pair_codes():
                self._pair_audit("the web chat started: the unspent pairing code was ended")
            store.prune_events()
            if self.cancel_turn is not None:
                store.clear_turn_controls()
            try:
                self.relink()
            except Exception as e:
                log.warning("web chat: links to the primary not rewritten: %s", e)
            if self.inbound is None:
                self._ensure_own_channels()
            self._mute_defaults()
            self.store.color_rooms()
            # Before the first request: a phone of an install in its grace
            # must not meet a 401 while the mark is not written yet.
            self._mark_tcp_grace()
            cls = _Server6 if ":" in self.bind else _Server
            srv = cls((self.bind, self.port), _Handler, max_per_peer=self.peer_connections)
            srv.frontend = self
            self.port = int(srv.server_address[1])
            self._stop.clear()
            self._server = srv
            self._thread = threading.Thread(target=srv.serve_forever,
                                            kwargs={"poll_interval": self.poll_s},
                                            name="webchat-http", daemon=True)
            self._thread.start()
            self._tail = threading.Thread(target=self._tail_events, name="webchat-tail",
                                          daemon=True)
            self._tail.start()
            if DARWIN and self.tailscale_login and self.trust_tailscale_header:
                # The standalone app's code signature takes seconds to check;
                # check it now, not on the first request (mac_peer.warm).
                threading.Thread(target=mac_peer.warm, name="webchat-mac-peer",
                                 daemon=True).start()
            if web_push.AVAILABLE:
                self.push.prune()
                self.push.start()
            log.info("web chat serving on %s:%d%s/", self.bind, self.port, self.base_path)
            self._start_unix()
            if self.tailscale_login and self.trust_tailscale_header:
                tailnet_source.publish_posture(self.signin_posture, owner=self.store)
                threading.Thread(target=self._grace_notice, name="webchat-grace",
                                 daemon=True).start()
            log.info("web chat search reads %s", "the FTS5 index" if self.store.search_mode == "fts5"
                     else "each message (no FTS5 in this SQLite)")
            self._start_relay()
            self.refresh_bundle()
            if self.thread_states is not None:
                self.thread_states.start()
            if self.light is not None:
                self._light_thread = threading.Thread(target=self._light_loop, name="webchat-light",
                                                      daemon=True)
                self._light_thread.start()
            if self.home is not None:
                self._home_thread = threading.Thread(target=self._home_loop, name="webchat-home",
                                                     daemon=True)
                self._home_thread.start()

    def _light_loop(self) -> None:
        """The status light's tick, every LIGHT_TICK_S seconds until stop:
        the host reads its sources and tells the open apps of a change. A
        failed tick is logged and the next one runs."""
        while not self._stop.is_set():
            try:
                self.light.tick()
            except Exception:
                log.exception("web chat: the status light's tick failed")
            self._stop.wait(LIGHT_TICK_S)

    def _home_loop(self) -> None:
        """Home's tick, every HOME_TICK_S seconds until stop: the host reads
        its sources, marks the store (Home runs) and tells the open apps of
        a change. A failed tick is logged and the next one runs. A source
        that moved in between (`home.moved`, where the host has it) runs it
        within HOME_LOOK_S."""
        moved = getattr(self.home, "moved", None) or (lambda: False)
        while not self._stop.is_set():
            try:
                self.home.tick()
            except Exception:
                log.exception("web chat: Home's tick failed")
            try:
                self.store.home_mark()
            except Exception:
                log.exception("web chat: Home's tick was not marked")
            until = time.monotonic() + HOME_TICK_S
            while time.monotonic() < until and not self._stop.wait(min(HOME_LOOK_S, HOME_TICK_S)):
                try:
                    if moved():
                        break
                except Exception:
                    log.exception("web chat: Home could not say if it moved")
                    moved = lambda: False  # noqa: E731  the tick alone from here

    def home_changed(self) -> None:
        """Home changed: a `home` event, so every open app reads it again
        (each with its own time zone)."""
        self.store.home_emit({"at": time.time()})

    def light_changed(self, summary: dict) -> None:
        """The light's level or its conditions changed: a `light` event with
        the summary, so every open app redraws it."""
        self.store.light_emit(summary)

    def light_clear(self) -> None:
        """Every condition the light pushed has cleared: the push queued
        under LIGHT_TAG is dropped and each browser it reached gets a clear,
        which closes the notification. Never raises."""
        self._clear_tag(LIGHT_TAG, "the status light's recovery")

    def _clear_shown(self, tag: str, upto: int | None = None) -> None:
        """Clear `tag` on each browser a push under it reached
        (web_push.Pusher.clear), or is on its way to (Pusher.cleared, with
        `upto`: no push when it has not gone, one clear after it when it
        has)."""
        if self._push is not None:      # without a pusher nothing is on its way
            self._push.cleared(tag, upto)
        owed = self.store.push_shown_take(tag)
        if owed:
            self.push.clear(tag, owed, wait=self.writer_only)

    def _clear_tag(self, tag: str, why: str) -> None:
        """Drop the push queued under `tag` and clear it everywhere
        (_clear_shown). Never raises."""
        if not web_push.AVAILABLE:
            return
        try:
            self.store.push_cancel(tag)
            self._clear_shown(tag)
        except Exception:
            log.exception("web chat: %s did not clear its notifications", why)

    # the relay (docs/webchat-relay.md)

    def relay_block(self) -> dict:
        """The web block's `relay` block; {} when there is none or it is
        off (`enabled: false`)."""
        relay = self.cfg.get("relay")
        if not isinstance(relay, dict) or not relay or relay.get("enabled", True) is False:
            return {}
        return relay

    def relay_origin(self) -> str:
        """The configured relay's origin (scheme, host, port), or ""."""
        parts = urllib.parse.urlsplit(str(self.relay_block().get("url") or ""))
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        return origin if _ORIGIN_RE.match(origin) else ""

    def relay_source(self) -> str:
        """The relay as connect-src names it: its origin, and its path as a
        prefix (`https://host/relay/`) when it has one, so the page reaches
        that path of a shared host and nothing else there. "" when the URL
        is not a plain origin and path."""
        origin = self.relay_origin()
        path = urllib.parse.urlsplit(str(self.relay_block().get("url") or "")).path.rstrip("/")
        if not origin or not _RELAY_PATH_RE.match(path):
            return ""
        return f"{origin}{path}/" if path else origin

    def _html_csp(self) -> str:
        """The pages' policy: with a relay configured, connect-src names it,
        so the app served here can reach the relay when this server cannot
        be reached (off the tailnet)."""
        source = self.relay_source()
        if not source:
            return HTML_CSP
        return HTML_CSP.replace("connect-src 'self'", f"connect-src 'self' {source}")

    def _relay_device_ids(self) -> set[str] | None:
        """The relay devices still paired; None when no relay runs. A push
        subscription that names another device is dropped."""
        relay = self.relay
        if relay is None:
            return None
        try:
            return {d["id"] for d in relay.devices()}
        except Exception:
            log.exception("web chat: the relay's devices could not be read")
            return None

    def _relay_notice(self, text: str) -> None:
        """A notice from the relay client (a new device) in the owner's DM.
        In shadow mode the composite sets `notice`, which posts in the
        primary's DM and mirrors it; standalone, the web DM is `dm`, and the
        notice opens its thread as a notifier's (RELAY_ORIGIN), so it
        pushes: a device to approve, or one to remove, needs the owner."""
        if self.notice is not None:
            self.notice(text)
        else:
            self.post(DM_ID, text, origin=RELAY_ORIGIN)

    def loopback_url(self) -> str:
        """This server on loopback, base path included: where the relay
        client replays a phone's requests."""
        host = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1"}.get(self.bind, self.bind)
        host = f"[{host}]" if ":" in host else host
        return f"http://{host}:{self.port}{self.base_path}"

    def _start_relay(self) -> None:
        """Start the relay client when the web block names a relay. The
        block is a trust setting: ea_config.get_chat keeps it only from the
        owner-private chat.json. The key file defaults to the store's
        directory (the owner-private one). A relay that does not start is
        logged, and the chat goes on serving the tailnet."""
        relay = self.relay_block()
        if not relay:
            return
        try:
            from .relay_client import start_relay
            cfg = dict(self.cfg)
            cfg["pair_token_file"] = str(self.pair_token_file)
            if not relay.get("key_file"):
                cfg["relay"] = {**relay, "key_file": str(self.store_path.parent / RELAY_KEY_FILE)}
            why = self._key_file_refusal(Path(os.path.expanduser(str(cfg["relay"]["key_file"]))))
            if why:
                log.error("web chat: the relay is off: %s", why)
                return
            self.relay = start_relay(cfg, self.loopback_url(), logger=log,
                                     notify=self._relay_notice)
        except Exception:
            log.exception("web chat: the relay did not start")
            self.relay = None

    def _key_file_refusal(self, path: Path) -> str | None:
        """Why the relay key file may not live at `path`: inside the
        resident's tree, in a directory another user may write (where the
        file could be deleted for a new identity, or an old copy put back
        with a removed device in it), or a file not this user's alone."""
        root = _inside(path, self.untrusted_roots)
        if root is not None:
            return f"{path} is inside {root}, which another user controls"
        if os.path.lexists(path.parent):
            why = _guarded_dir_problem(path.parent)
            if why:
                return why
        return private_problem(path, "file") if os.path.lexists(path) else None

    def _config_refusal(self) -> str | None:
        if not self.trusted_config:
            return ("the chat block does not come from the owner-private chat.json, so its "
                    "bind, public_url, login and token file may not be the owner's; the web "
                    "chat serves only that block (docs/security-model.md, Web chat)")
        return None

    def _place_refusal(self) -> str | None:
        """Why the store or the pairing token may not live where the block
        puts them, checked before either is opened or written: inside the
        resident's tree, or in a directory that is there and not this
        user's alone (the store's) or that others may write (the token's)."""
        d, p = self.store_path.parent, self.pair_token_file
        for path in (d, p):
            root = _inside(path, self.untrusted_roots)
            if root is not None:
                return f"{path} is inside {root}, which another user controls"
        if os.path.lexists(d):
            why = private_problem(d, "dir")
            if why:
                return why
        if os.path.lexists(p.parent):
            return _guarded_dir_problem(p.parent)
        return None

    def _store_refusal(self) -> str | None:
        """Why the opened store may not be served: its directory and file
        must be this user's alone."""
        return (private_problem(self.store_path.parent, "dir")
                or private_problem(self.store_path, "file"))

    def _token_refusal(self) -> str | None:
        """Why the pairing token file may not be trusted. A missing file is
        no refusal (the cookie is then off); one that is there must be this
        user's alone, in a directory no other user can write."""
        p = self.pair_token_file
        if not os.path.lexists(p):
            return None
        return _guarded_dir_problem(p.parent) or private_problem(p, "file")

    def _tail_events(self) -> None:
        """Every tail_s seconds, hand the open streams the events other
        processes wrote to the store (WebStore.deliver_new), then post the
        scheduled posts now due (post_due); every bundle_check_s, check the
        app's files against the signed bundle."""
        next_check = time.monotonic() + self.bundle_check_s
        while not self._stop.wait(self.tail_s):
            try:
                self.store.deliver_new()
            except Exception as e:
                # The next read tries again: a busy or failed read loses nothing.
                log.warning("web chat: reading the event log failed: %s", e)
            self.post_due()
            if time.monotonic() >= next_check:
                next_check = time.monotonic() + self.bundle_check_s
                try:
                    self.check_bundle()
                except Exception as e:
                    log.warning("web chat: checking the app's files failed: %s", e)

    # the signed app bundle (docs/webchat.md, Code integrity)

    @property
    def bundle(self) -> web_bundle.Bundle | None:
        """The app's signed bundle; None before start() or without the
        cryptography package."""
        return self._bundle

    def bundle_hash(self) -> str:
        """The bundle hash the bot signs now; "" when it signs none. A front
        end that is not serving (the owner's CLI) signs on first use when
        its block names a relay, with the relay key file's key, so its hash
        is the serving bot's for the same files."""
        if self._bundle is None and self.relay_block() and relay_crypto.AVAILABLE \
                and self._server is None:
            self.refresh_bundle()
        bundle = self._bundle
        return bundle.hash if bundle is not None else ""

    def _key_file(self) -> Path | None:
        """The relay key file the relay block names (or its default beside
        the store), when it is there and may be trusted."""
        relay = self.relay_block()
        if not relay:
            return None
        path = Path(os.path.expanduser(str(relay.get("key_file")
                                           or self.store_path.parent / RELAY_KEY_FILE)))
        return path if os.path.lexists(path) and not self._key_file_refusal(path) else None

    def _signing_key(self) -> bytes:
        """The Ed25519 key that signs the app: the relay key file's when a
        relay is configured (the key a relay-origin phone pins), else one
        made for this process."""
        try:
            if self.relay is not None:
                return self.relay.store.signing_keypair()[0]
            path = self._key_file()
            if path is not None:
                from .relay_client import KeyStore
                return KeyStore(path).signing_keypair()[0]
        except Exception as e:
            log.error("web chat: the relay key file holds no signing key (%s); the app is "
                      "signed with a key of this process alone", e)
        if self._own_sign_key is None:
            self._own_sign_key = relay_crypto.signing_keypair()[0]
        return self._own_sign_key

    def refresh_bundle(self) -> str:
        """Hash and sign the files under webui/ again, and serve the new
        manifest; the bundle hash, or "" when the bot cannot sign (no
        cryptography package). A phone's check then compares with this one."""
        if not relay_crypto.AVAILABLE:
            log.warning("web chat: the app is not signed: the cryptography package is missing")
            return ""
        try:
            new = web_bundle.Bundle(self.webui_dir, self._signing_key(), self.page_headers(),
                                    self.written_files())
        except Exception:
            log.exception("web chat: signing the app failed")
            return ""
        with self._bundle_lock:
            old, self._bundle = self._bundle, new
            self._bundle_warned = set()
        if new.skipped:
            log.warning("web chat: the manifest leaves out %s", ", ".join(new.skipped))
        if old is None:
            log.info("web chat: signed the app, %d files, bundle %s", len(new.files),
                     new.hash[:16])
        elif old.hash != new.hash:
            log.warning("web chat: signed the app again, bundle %s; changed: %s", new.hash[:16],
                        ", ".join(web_bundle.diff(old.files, new.files)) or "built_at")
            # A deploy that changed only the app's files restarts nothing, so the
            # open apps hear of it here (app.js lookAgain).
            store = self._store
            if store is not None:
                try:
                    store.note_release(new.hash)
                except Exception as e:
                    log.warning("web chat: the open apps were not told of the release: %s", e)
        return new.hash

    def brand(self) -> dict[str, Any]:
        """The names the app shows (names.py), for /api/me: the product's,
        the assistant's and the engine's, the powered-by line ("" when the
        product goes by the engine's name), and the web manifest the app's
        Home Screen link names when the product has a name of its own."""
        return {**_names.current(), "powered_by": _names.powered_by(),
                "manifest": BRAND_MANIFEST if self.brand_manifest() is not None else None}

    def brand_manifest(self) -> bytes | None:
        """The bytes of BRAND_MANIFEST: webui/manifest.webmanifest with the
        product's name and the assistant's in its description; None when the
        file already says them, or cannot be read."""
        try:
            doc = json.loads((self.webui_dir / "manifest.webmanifest").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(doc, dict):
            return None
        n = _names.current()
        named = {**doc, "name": n["product"], "short_name": n["product"],
                 "description": f"Chat with {n['assistant']}, your {n['product']} assistant."
                 if n["assistant"] != n["product"] else f"Chat with your {n['product']} assistant."}
        if all(named[k] == doc.get(k) for k in ("name", "short_name")):
            return None
        return (json.dumps(named, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    def written_files(self) -> dict[str, bytes]:
        """The files of the app the bot writes beside headers.json, by
        name: the branded web manifest, when there is one."""
        data = self.brand_manifest()
        return {BRAND_MANIFEST: data} if data is not None else {}

    def written_file(self, rel: str) -> bytes | None:
        """The bytes of a file of the app the bot writes (headers.json, the
        branded web manifest): the signed bundle's copy, else, with no
        bundle, the one it would write; None for any other name."""
        bundle = self._bundle
        if bundle is not None:
            return bundle.written.get(rel)
        return self.brand_manifest() if rel == BRAND_MANIFEST else None

    def page_headers(self) -> dict[str, dict[str, str]]:
        """The security headers the app's page is served with, which the
        bot signs with the files (headers.json): a phone that keeps a
        release it took through the relay keeps the release's policy too."""
        return {"index.html": {"Content-Security-Policy": self.html_csp, **dict(COMMON_HEADERS)}}

    def _warn_unsigned(self, paths: list[str], why: str) -> None:
        key = (tuple(paths), why)
        with self._bundle_lock:
            if key in self._bundle_warned:
                return
            self._bundle_warned.add(key)
        log.warning("web chat: %s no longer match%s the app the bot signed (%s); a "
                    "phone refuses them until the bot signs again (refresh_bundle or a restart)",
                    ", ".join(paths), "es" if len(paths) == 1 else "", why)

    def check_bundle(self) -> list[str]:
        """The files under webui/ that no longer match the signed bundle
        (changed, added or gone). The deployed tree is what the bot vouches
        for, so a change on disk (a deploy that did not restart the bot)
        is signed again at once, and the manifest the phones fetch next
        names the files they are served."""
        bundle = self._bundle
        if bundle is None:
            return []
        changed = bundle.changes()
        if changed:
            self.refresh_bundle()
        return changed

    def note_served(self, rel: str, data: bytes) -> bool:
        """Whether `data`, served as `rel`, is the file the bot signed. A
        served file the signing does not name is the first sign of a
        deploy, so the files are signed again before the phone that got
        it asks for the manifest; a file that differs from the disk as well
        (served from somewhere else) is logged once and stays unsigned."""
        bundle = self._bundle
        if bundle is None or bundle.matches(rel, data):
            return True
        if bundle.changes():
            self.refresh_bundle()
            return self._bundle is not None and self._bundle.matches(rel, data)
        self._warn_unsigned([rel], "served " + web_bundle.sha256_hex(data)[:16])
        return False

    def run_forever(self) -> None:
        """Block until stop(); the server runs on its own thread."""
        while not self._stop.wait(1.0):
            pass

    def stop(self) -> None:
        """Stop the relay client, stop serving, stop tailing the event log
        and close every event stream."""
        self._stop.set()
        with self._life_lock:
            srv, self._server = self._server, None
            usrv, self._unix_server = self._unix_server, None
            tail, self._tail = self._tail, None
            relay, self.relay = self.relay, None
        if tailnet_source._POSTURE and self._store is not None \
                and tailnet_source._POSTURE[0][1] is self._store:
            tailnet_source.publish_posture(None)
        if usrv is not None:
            usrv.shutdown()
            usrv.server_close()
            self._remove_own_socket()
        if relay is not None:
            relay.stop()
        if self.thread_states is not None:
            self.thread_states.stop()
        light, self._light_thread = self._light_thread, None
        if light is not None and light is not threading.current_thread():
            light.join(timeout=5)
        if self._store is not None:
            self._store.close_subscribers()
        if self._push is not None:
            self._push.stop()
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        if tail is not None and tail is not threading.current_thread():
            tail.join(timeout=5)

    def _own_socket(self) -> bool:
        """True when unix_path is a socket this process's user owns (a stale
        one of this chat's); False when nothing is there; OSError for
        anything else, which is never removed."""
        try:
            st = os.lstat(self.unix_path)
        except FileNotFoundError:
            return False
        if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.geteuid():
            return True
        raise OSError(f"{self.unix_path} is there and is not this chat's socket")

    def _remove_own_socket(self) -> None:
        try:
            if self.unix_path and self._own_socket():
                os.unlink(self.unix_path)
        except OSError:
            pass

    def _start_unix(self) -> None:
        """Serve the same app on unix_path, mode 0600 in the private
        directory, for tailscale serve's `unix:` target. A failure is
        logged and the TCP listener serves alone."""
        if not self.unix_path:
            return
        parent = Path(self.unix_path).parent
        root = _inside(parent, self.untrusted_roots)
        why = (f"{parent} is inside {root}, which another user controls" if root is not None
               else private_problem(parent, "dir"))
        if why:
            log.warning("web chat: no Unix socket for tailscale serve at %s: %s", self.unix_path, why)
            return
        try:
            if self._own_socket():
                os.unlink(self.unix_path)
            usrv = _UnixServer(self.unix_path, _Handler)
            os.chmod(self.unix_path, 0o600)
        except OSError as e:
            log.warning("web chat: no Unix socket for tailscale serve at %s: %s", self.unix_path, e)
            return
        usrv.frontend = self
        self._unix_server = usrv
        self._unix_thread = threading.Thread(target=usrv.serve_forever,
                                             kwargs={"poll_interval": self.poll_s},
                                             name="webchat-unix", daemon=True)
        self._unix_thread.start()
        log.info("web chat serving on unix:%s for tailscale serve", self.unix_path)

    def serve_line(self) -> str:
        """The command that points tailscale serve at the chat's Unix
        socket, on public_url's port and the base path."""
        port = WEB_SERVE_PORT
        try:
            port = urllib.parse.urlsplit(self.public_url).port or port
        except ValueError:
            pass
        return (f"sudo tailscale serve --bg --https={port} --set-path {self.base_path or '/'} "
                f"unix:{self.unix_path}")

    def _mark_tcp_grace(self) -> None:
        """On the first start on this code, record when the TCP grace began:
        now for an install that has run (its store, made before this code,
        holds messages) and takes the header; "none" for any other. A store
        this code made carries "none" from its creation (WebStore), so a
        command-line sender or a refused start that made it first leaves no
        grace."""
        try:
            if self.store._meta_get(TCP_GRACE_KEY) is None:
                # A Mac took no header before this code, so no phone signed
                # in with it there and its installs get no grace.
                old = bool(self.tailscale_login) and self.trust_tailscale_header \
                    and not DARWIN and self.store.any_message()
                self.store._meta_set(TCP_GRACE_KEY, str(time.time()) if old else "none")
        except Exception as e:  # the grace is a convenience; never stop the start for it
            log.warning("web chat: the TCP grace was not recorded: %s", e)

    def tcp_grace_until(self) -> float | None:
        """When this install's TCP grace ends; None for none, and always on
        a Mac, which never took the header before (a store brought over
        from Linux carries a mark that does not apply there)."""
        if DARWIN:
            return None
        try:
            return float(self.store._meta_get(TCP_GRACE_KEY) or "") + TCP_GRACE_S
        except (TypeError, ValueError, ChatError, sqlite3.Error):
            return None

    def _in_grace(self) -> bool:
        until = self.tcp_grace_until()
        return until is not None and time.time() < until

    def _grace_notice(self) -> None:
        """Once per install, while its grace is what keeps the header working
        over TCP: a must-read notice that names the two steps and the day the
        grace ends (the status light shows it, and pushes)."""
        try:
            if self.store._meta_get(TCP_GRACE_NOTICE_KEY):
                return
            level, detail, fix = self.signin_posture()
            if level != "problem":
                return
            until = self.tcp_grace_until()
            day = tailnet_source.grace_date(until) if until else ""
            self.store.light_notice_add(
                TCP_GRACE_NOTICE,
                f"The sign-in from your phone keeps working until {day} on the earlier checks. "
                f"Before then do one of the two steps on the computer: {fix}. After {day} each "
                f"browser that is not paired asks for the sign-in code ({self.pair_text()}). "
                f"({detail})")
            self.store._meta_set(TCP_GRACE_NOTICE_KEY, str(time.time()))
        except Exception as e:  # a notice that fails is logged; the light still warns
            log.warning("web chat: the TCP grace notice was not posted: %s", e)

    def _blocked(self) -> bool:
        """resident_blocked for the assistant's account, kept BLOCKED_TTL_S."""
        at, seen = self._blocked_seen
        now = time.monotonic()
        if at and now - at < BLOCKED_TTL_S:
            return seen
        seen = bool(tailnet_source.resident_blocked(self.resident_user))
        self._blocked_seen = (now, seen)
        return seen

    def pair_text(self) -> str:
        """The pairing step: a one-time code from Settings or the owner's
        command on the bot's computer, or the long-lived token, saying
        where it is (under the owner's home as ~/..., never the account's
        name)."""
        p = self.pair_token_file
        try:
            where = "~/" + str(p.resolve().relative_to(Path.home().resolve()))
        except (OSError, ValueError, RuntimeError):
            where = f"{p.name} in the bot's private folder"
        return ("pair this browser once with a one-time code: on the bot's computer open "
                "Settings, then Pair a browser, or run python3 scripts/webchat-pair.py "
                f"(the pairing token in {where} works as well)")

    def signin_posture(self) -> tuple[str, str, str]:
        """(level, detail, fix) of the Tailscale sign-in as it stands
        (tailnet_source.posture), for the status light."""
        facts = tailnet_source.node_facts()
        return tailnet_source.posture(
            facts, tailnet_source.last_problem(),
            socket_path=self.unix_path if self._unix_server is not None else "",
            tcp_mode=self.tcp_header, blocked=self._blocked(),
            serve_line=self.serve_line() if self._unix_server is not None else "",
            grace_until=self.tcp_grace_until())

    def ping(self) -> bool:
        if self.refused or not self.store.ok():
            return False
        return self._thread is None or self._thread.is_alive()

    @property
    def url(self) -> str:
        """The server's own loopback URL, base path included."""
        host = f"[{self.bind}]" if ":" in self.bind else self.bind
        return f"http://{host}:{self.port}{self.base_path}"

    def _ensure_own_channels(self) -> None:
        """The standalone channels: the EA channel, the DM and, while it is
        on, Scheduling. Turned off, an existing Scheduling row is archived
        (its threads stay); turned on again, it comes back."""
        for cid, name, kind in ((MAIN_ID, MAIN_NAME, "main"), (DM_ID, DM_NAME, "dm")):
            if self.store.channel(cid) is None:
                self.store.upsert_channel(cid, name, kind)
        row = self.store.channel(SCHED_ID)
        if row is None:
            if self.sched_on:
                self.store.upsert_channel(SCHED_ID, SCHED_NAME, "sched")
            return
        archived = not self.sched_on
        if row["kind"] == "sched" and bool(row["archived"]) != archived:
            self.store.set_channel(SCHED_ID, archived=archived)

    def _mute_defaults(self) -> None:
        """Mute the health channel (the web block's notify.health) once per
        store: the sentinel and the nightly reviews post there for the
        record, and its count stays off the menu badge. An unmute after it
        stays (Store.mute_once); the EA channel and the DM are never muted."""
        cid = self._health_id()
        try:
            if cid and self.store.mute_once(cid):
                log.info("web chat: the health channel %s is muted (once; unmute from its menu)", cid)
        except sqlite3.Error as e:
            log.warning("web chat: the health channel's default mute was not written: %s", e)

    def _health_id(self) -> str:
        """The channel the web block's notify.health names, or ""."""
        notify = self.cfg.get("notify")
        entry = notify.get("health") if isinstance(notify, dict) else None
        return str(entry.get("channel") or "") if isinstance(entry, dict) else ""

    # debug mode (docs/webchat.md, Debug mode)

    def diagnostic_channels(self) -> set[str]:
        """The channels that hold only the bot's own reports: the health
        channel (notify.health) when the store holds it as a room. A fixed
        place (the EA channel, the DM, Scheduling, the digests) never is."""
        cid = self._health_id()
        row = self.store.channel(cid) if cid else None
        return {cid} if row is not None and row["kind"] == "room" else set()

    def projects_of_rooms(self) -> dict[str, dict]:
        """{room id: {"id", "name", "status", "domain"}} from the host
        (room_projects): the project explorer filters by the status and
        groups by the domain; {} without one or when it fails (logged)."""
        if self.room_projects is None:
            return {}
        try:
            got = self.room_projects()
        except Exception as e:
            log.warning("web chat: the rooms' projects could not be read: %s", e)
            return {}
        return {str(k): {"id": str(v.get("id") or ""), "name": card_text.short(str(v.get("name") or ""), 60),
                         "status": str(v.get("status") or "active") if str(v.get("status") or "active") in PROJECT_STATUSES else "active",
                         "domain": card_text.short(str(v.get("domain") or ""), 30)}
                for k, v in (got or {}).items() if isinstance(v, dict) and v.get("id")}

    def room_hint(self, channel: str, text: str) -> dict | None:
        """The room a new topic in the EA channel names (project_hint), as
        {"channel", "project", "name"}, while that room is open; None for
        another place, no hook, no match, or a failure (logged)."""
        row = self.store.channel(channel) or {}
        if self.project_hint is None or row.get("kind") != "main":
            return None
        try:
            got = self.project_hint(text)
        except Exception as e:
            log.warning("web chat: no project hint: %s", e)
            return None
        room = self.store.channel(str((got or {}).get("channel") or "")) if isinstance(got, dict) else None
        if not room or room.get("kind") != "room" or room.get("archived"):
            return None
        return {"channel": room["id"], "project": str(got.get("project") or ""),
                "name": card_text.short(str(got.get("name") or room.get("name") or ""), 60)}

    def hidden_channels(self) -> set[str]:
        """The channels the drawer leaves out now: the diagnostic channels
        while the host's debug mode is off, none while it is on. A switch
        that cannot be read hides nothing."""
        try:
            if self.debug_on is None or self.debug_on():
                return set()
        except Exception as e:
            log.warning("web chat: debug mode could not be read: %s", e)
            return set()
        return self.diagnostic_channels()

    def debug_changed(self) -> None:
        """After the host changed debug mode: a `channel` event for each
        diagnostic channel, carrying `hidden` as it is now, so every open
        app shows or hides it at once."""
        hidden = self.hidden_channels()
        for cid in sorted(self.diagnostic_channels()):
            self.store.touch_channel(cid, hidden=cid in hidden)

    def _ensure_pair_token(self) -> None:
        p = self.pair_token_file
        if p.exists():
            return
        try:
            p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                         0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(32) + "\n")
            log.info("web chat: pairing token written to %s", p)
        except FileExistsError:
            pass
        except OSError as e:
            log.warning("web chat: could not write the pairing token at %s: %s", p, e)

    def pair_token(self) -> str:
        """The pairing token, read fresh so a replaced file takes effect; ""
        when there is none, or when the file holds fewer than
        MIN_PAIR_TOKEN characters (refused, with a log line)."""
        try:
            token = self.pair_token_file.read_text().strip()
        except OSError:
            return ""
        if len(token) < MIN_PAIR_TOKEN:
            if token:
                mark = hashlib.sha256(token.encode("utf-8")).hexdigest()
                if mark != self._short_token_logged:
                    self._short_token_logged = mark
                    log.warning("web chat: the pairing token in %s is shorter than %d "
                                "characters; pairing by token is off until it is replaced",
                                self.pair_token_file, MIN_PAIR_TOKEN)
            return ""
        return token

    def pair_refusal(self) -> str | None:
        """Why no pairing code may be made or spent now, in the words
        start() refuses to serve with; None when one may. A writer-only
        copy (the owner's command) opens the store without start()'s
        checks, so a code is checked here: never one from a chat block that
        is not the owner's, or a store or token another user could reach."""
        why = self._config_refusal() or self._place_refusal() or self._store_refusal() \
            or self._token_refusal()
        if not why and not self.pair_token():
            why = (f"there is no pairing token in {self.pair_token_file} (or it is shorter than "
                   f"{MIN_PAIR_TOKEN} characters), so pairing is off")
        return why

    def new_pair_code(self, via: str = "Settings", by: str = "") -> tuple[str, str, float]:
        """(code, link, expiry) for a one-time pairing: a random code whose
        hash the store keeps for PAIR_CODE_TTL_S, and the link that opens
        the app with it (the code in the fragment, so no server or proxy
        log holds it). For the owner alone: the owner's own web chat
        (`POST /api/pair/code`, `via` "Settings") and the owner's command
        (scripts/webchat-pair.py, `via` "the command") call it; the store is
        owner-private, so the assistant's account can neither make nor read
        one. `by` is the paired browser it was made in. The pairing log
        gets one line, without the code. ChatError when pair_refusal()
        says why not; PairLimit past the limit (WebStore.add_pair_code)."""
        why = self.pair_refusal()
        if why:
            raise ChatError(f"no pairing code was made: {why}")
        code = secrets.token_urlsafe(24)
        expires = self.store.add_pair_code(code, via=via, by=by)
        self._pair_audit(f"a pairing code was made in {via}"
                         + (f" (in the paired browser {by})" if by else "")
                         + f"; it works once, until {_clock(expires)}")
        base = self.public_url or self.url
        return code, f"{base.rstrip('/')}/#{PAIR_CODE_FRAGMENT}={code}", expires

    def pair_browser(self, code: str, user_agent: str = "", *,
                     later: list[Callable[[], None]] | None = None) -> str | None:
        """Spend a one-time code for the browser that sent it: the value
        of that browser's own cookie (a new row in the store's pair_devices,
        the secret kept as a hash, made in the transaction that spends the
        code), or None for a code that is not good.
        A pairing writes one line to the pairing log and tells the owner
        once, in the chat and on the status light, with the step to undo it:
        now, or with `later` as a call the caller makes once it holds no lock.
        ChatError when pair_refusal() says pairing is off."""
        why = self.pair_refusal()
        if why:
            raise ChatError(f"pairing is off: {why}")
        label = ua_label(user_agent)
        made = self.store.pair_with_code(code, label, self.pair_hash()) if 0 < len(code) <= 128 else None
        if made is None:
            return None
        self._pair_audit(f"a browser was paired ({label}, id {made['id']}) with a code made in "
                         f"{made['via'] or 'an unnamed place'}")
        tell = functools.partial(
            self._pair_tell, PAIRED_NOTICE,
            f"A browser ({label}) was paired with {_names.product()} at "
            f"{_clock(time.time())}. If that was not you, open Settings, then Paired "
            f"browsers, and tap Remove beside it: it is signed out at once.")
        if later is None:
            tell()
        else:
            later.append(tell)
        return f"dv1.{made['id']}.{made['secret']}"

    def pair_failed(self, *, later: list[Callable[[], None]] | None = None) -> None:
        """Count one wrong one-time code. At PAIR_FAIL_NOTICE in
        PAIR_FAIL_WINDOW_S the pairing log gets one line per window, with
        the count since this start, and the owner hears of it: never while
        a notice of it waits unread, and at most once per
        PAIR_FAIL_NOTICE_EVERY_S (the store's own record, so a restart
        starts no new count). `later` as in pair_browser."""
        now = time.monotonic()
        self._pair_fails.append(now)
        self._pair_fail_total += 1
        recent = [t for t in self._pair_fails if now - t < PAIR_FAIL_WINDOW_S]
        logged = self._pair_fails_logged
        if len(recent) < PAIR_FAIL_NOTICE or (logged is not None and now - logged < PAIR_FAIL_WINDOW_S):
            return
        self._pair_fails_logged = now
        self._pair_audit(f"pairing codes that are not valid were tried: {self._pair_fail_total} since "
                         f"the web chat started, {len(recent)} of them in the last "
                         f"{PAIR_FAIL_WINDOW_S // 60} minutes")
        try:
            last = self.store.light_notice_last(PAIR_FAILS_NOTICE)
        except Exception as e:
            log.warning("web chat: the last notice of wrong pairing codes could not be read: %s", e)
            return
        if last is not None and (last["read_at"] is None
                                 or abs(time.time() - (last["at"] or 0)) < PAIR_FAIL_NOTICE_EVERY_S):
            return
        tell = functools.partial(
            self._pair_tell, PAIR_FAILS_NOTICE,
            f"Someone tried pairing codes that are not valid, the last at {_clock(time.time())}. "
            f"No browser was paired. If that was not you, look at who can reach "
            f"{_names.product()} on your network. The count is in {PAIR_LOG_FILE} beside the "
            f"chat's store.")
        if later is None:
            tell()
        else:
            later.append(tell)

    def paired_browsers(self, this: str = "") -> dict:
        """What Settings lists under Paired browsers: each browser paired
        with a one-time code, and `token`, whether browsers may also be
        paired with the long-lived token (one row there, for all of them:
        the server cannot tell them apart)."""
        rows = [{**r, "this": r["id"] == this} for r in self.store.pair_devices(self.pair_hash())]
        return {"devices": rows, "token": bool(self.pair_token()),
                "token_file": str(self.pair_token_file)}

    def remove_paired_browser(self, did: str) -> list[str]:
        """Remove one paired browser (and each paired from a code made in
        it): its cookie is refused from its next request on, and its open
        streams end. The ids removed."""
        rows = self.store.remove_pair_device(did)
        for r in rows:
            self._pair_audit(f"a paired browser was removed ({r['label']}, id {r['id']})")
        return [r["id"] for r in rows]

    def _pair_tell(self, kind: str, text: str) -> None:
        """A must-read notice of a pairing event: on the status light, and
        in the chat. A notice that fails is logged; the pairing stands."""
        try:
            self.store.light_notice_add(kind, text)
        except Exception as e:
            log.warning("web chat: the status light did not take a pairing notice: %s", e)
        try:
            self._relay_notice(text)
        except Exception as e:
            log.warning("web chat: a pairing notice was not posted in the chat: %s", e)

    def _pair_audit(self, line: str) -> None:
        """One line in the bot's log and in the pairing log (PAIR_LOG_FILE,
        beside the store, mode 0600 whatever it was). Never a code, a hash
        or a cookie. One thread rotates and writes at a time."""
        log.info("web chat pairing: %s", line)
        path = self.store_path.parent / PAIR_LOG_FILE
        try:
            with self._pair_log_lock:
                try:
                    if path.stat().st_size > PAIR_LOG_MAX_BYTES:
                        os.replace(path, path.with_name(path.name + ".1"))
                except FileNotFoundError:
                    pass
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0),
                             0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    os.fchmod(f.fileno(), 0o600)
                    f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {line}\n")
        except OSError as e:
            log.warning("web chat: the pairing log at %s was not written: %s", path, e)

    def pair_link_refused(self, ended: bool) -> None:
        """Note a pairing link refused in the owner's words: one line in
        the pairing log per PAIR_LINK_LINE_EVERY_S, so no run of them
        pushes the record of a pairing out of the log; the bot's log gets
        each."""
        now = time.monotonic()
        line = ("a pairing link was typed into the chat: the text was refused"
                + (" and its code was ended" if ended else ""))
        last = self._pair_link_logged
        if last is not None and now - last < PAIR_LINK_LINE_EVERY_S:
            log.info("web chat pairing: %s", line)
            return
        self._pair_link_logged = now
        self._pair_audit(line)

    def pair_hash(self) -> str:
        """A hash of the pairing token now; "" when there is none. Push
        subscriptions made under another token are dropped (web_push)."""
        token = self.pair_token()
        return hashlib.sha256(token.encode("utf-8")).hexdigest() if token else ""

    # who is the owner

    def peer_is_tailscaled(self, peer: tuple, local: tuple) -> bool:
        """True when the client end of this connection belongs to
        tailscaled's uid (Linux): the module's peer_is_tailscaled."""
        return peer_is_tailscaled(peer, local)

    def header_refusal(self, forwarded: list[str], transport: str = "tcp") -> str:
        """Why the login header does not count on a connection proven to be
        the daemon's, as the 401 hint says it; "" when it counts
        (tailnet_source). Over loopback TCP also: this chat's
        tailscale_header_tcp, and in "auto" no header once tailscale serve
        reaches the chat on its Unix socket. A daemon that could not be
        read, or did not qualify, is read again (rate-limited)."""
        # During an install's grace the release table does not apply over
        # TCP (the floor, the TUN check and the source checks do).
        blocked = transport == "tcp" and (self._blocked() or self._in_grace())
        facts = tailnet_source.node_facts()
        if facts is None or tailnet_source.daemon_problem(
                facts, transport=transport, blocked=blocked)[0]:
            facts = tailnet_source.node_facts(refresh=True)
        pair = self.pair_text()
        if transport == "tcp":
            if self.tcp_header == "off":
                return ("header sign-in over TCP is off in this chat's settings "
                        f"(tailscale_header_tcp); {pair}")
            if self.tcp_header == "auto" and self._unix_server is not None \
                    and tailnet_source.routes_to(facts, self.unix_path):
                return ("tailscale serve reaches this chat on its Unix socket, so a request on "
                        f"its TCP port is not tailscale serve's; {pair}")
        return tailnet_source.refusal(forwarded, facts, transport=transport, blocked=blocked,
                                      pair=pair)

    def host_allowed(self, host: str) -> bool:
        """True when a request's Host names this server: public_url's host
        and port, or a loopback name with this server's port."""
        got = _hostport(host)
        if got is None:
            return False
        name, port = got
        pub = self.public_origin()
        if pub is not None and name == pub[1]:
            return (port if port is not None else (443 if pub[0] == "https" else 80)) == pub[2]
        return name in LOOPBACK_HOSTS and (port if port is not None else 80) == self.port

    def canonical_page(self, host: str, rest: str, query: str) -> str:
        """Where a browser that asked for the app's page by another name of
        this server should go: public_url, when it is https and `host` is
        one of this server's other names (a loopback name on its own port,
        the public name with a trailing dot or its short first label on the
        public port); else "". One install, one origin: a passkey, a day
        pass and the service worker are the origin's, so a laptop and a
        phone must not end up on two names for one bot. The relay's copy
        and the hosted copy are other servers, never asked here."""
        pub, got = self.public_origin(), _hostport(host)
        if pub is None or pub[0] != "https" or got is None:
            return ""
        name, port = got
        bare = name.rstrip(".")
        alias = (name in LOOPBACK_HOSTS and (port if port is not None else 80) == self.port) or (
            (port if port is not None else 443) == pub[2] and name != pub[1]
            and (bare == pub[1] or (bare == pub[1].split(".")[0] and "." in pub[1])))
        if not alias:
            return ""
        page = "/" if rest in ("", "/") else rest
        return f"{self.public_url}{page}" + (f"?{query}" if query else "")

    def app_addresses(self) -> dict:
        """{origin key: the app's address there} for each origin this app is
        known to run at: public_url on this server's own, the relay's copy
        and the hosted copy on theirs."""
        apps = {}
        if self.public_url:
            apps[_origin_key(self.public_url)] = self.public_url.rstrip("/") + "/"
        if self.relay is not None:
            from .relay_client import relay_app_url
            ru, ha = str(getattr(self.relay, "relay_url", "") or ""), str(getattr(self.relay, "hosted_app", "") or "")
            if ru:
                apps.setdefault(_origin_key(ru), relay_app_url(ru))
            if ha:
                apps.setdefault(_origin_key(ha), ha)
        apps.pop(None, None)    # an address that does not parse
        return apps

    def passkey_addresses(self, apps: dict) -> list[dict]:
        """[{"origin"}] for each address the owner's passkeys are for (the
        host's passkey_origins hook). The hook's word is a record that can
        be old or damaged, so an origin that is not in `apps`
        (app_addresses) is left out. [] with no hook."""
        if not callable(self.passkey_origins):
            return []
        try:
            got = [str(o) for o in self.passkey_origins() or [] if o]
        except Exception as e:
            log.warning("web chat: the passkeys' addresses were not read: %s", e)
            return []
        return [{"origin": o} for o in got if _origin_key(o) in apps]

    def public_origin(self) -> tuple[str, str, int] | None:
        """(scheme, host, port) of public_url; None when there is none."""
        return _origin_key(self.public_url) if self.public_url else None

    def loopback_origin(self, key: tuple[str, str, int] | None) -> bool:
        """True for an http origin on a loopback name and this server's port."""
        return key is not None and key[0] == "http" and key[1] in LOOPBACK_HOSTS \
            and key[2] == self.port

    # the owner's web messages, by primary id (shadow mode)

    @property
    def owner_ids_file(self) -> Path:
        return self.store_path.parent / OWNER_IDS_FILE

    def _read_owner_ids(self) -> frozenset:
        """The (channel, id) pairs in the owner-ids file, read again when
        the file changed. Empty when it is missing or is not this user's
        alone (a file another user could write proves nothing)."""
        p = self.owner_ids_file
        try:
            st = os.lstat(p)
        except OSError:
            return frozenset()
        # A change of content, mode, owner or links reads it (and checks it) again.
        stamp = (st.st_mtime_ns, st.st_size, st.st_mode, st.st_uid, st.st_ino, st.st_nlink)
        with self._owner_ids_lock:
            if self._owner_ids is not None and self._owner_ids[0] == stamp:
                return self._owner_ids[1]
        if private_problem(p, "file"):
            log.warning("web chat: %s is not this user's alone; it is ignored", p)
            return frozenset()
        try:
            data = json.loads(p.read_text())
            ids = frozenset((str(c), str(m)) for c, m in data.get("ids") or [])
        except (OSError, ValueError, TypeError, AttributeError):
            return frozenset()
        with self._owner_ids_lock:
            self._owner_ids = (stamp, ids)
        return ids

    def owner_posted(self, channel: str, msg_id: str) -> bool:
        """True when the primary's message `msg_id` in `channel` carries the
        owner's web input (posted as the bot): the history copy and
        chat_read take it as the owner's."""
        return bool(msg_id) and (str(channel), str(msg_id)) in self._read_owner_ids()

    def note_owner_post(self, channel: str, msg_id: str) -> None:
        """Record that the primary's message carries the owner's web input;
        the file keeps the newest OWNER_IDS_MAX. A failure is logged."""
        if not msg_id:
            return
        p = self.owner_ids_file
        with self._owner_ids_lock:
            try:
                data = json.loads(p.read_text()) if p.exists() else {}
                ids = [list(x) for x in data.get("ids") or []
                       if isinstance(x, list) and len(x) == 2]
            except (OSError, ValueError, AttributeError):
                ids = []
            item = [str(channel), str(msg_id)]
            if item not in ids:
                ids.append(item)
            ids = ids[-OWNER_IDS_MAX:]
            try:
                p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                _write_private(p, json.dumps({"v": 1, "ids": ids}).encode("utf-8"))
            except OSError as e:
                log.warning("web chat: the owner's message ids could not be kept: %s", e)
            self._owner_ids = None

    # helpers

    def _site(self) -> str:
        return self.public_url or self.base_path

    def _out(self, text: str) -> str:
        """The bot's text as the web app renders it: Slack marks become
        Markdown, and emoji shortcodes keep their Slack names, the names
        reactions use."""
        return mrkdwn_to_markdown(text, self.mention)

    def _local_links(self, text: str) -> str:
        """The bot's Markdown with each link to one of the primary's
        messages (a Slack permalink) pointing at that message here, when the
        store holds it. In shadow mode the core builds its links with the
        primary's permalink, so the pointer "... is in your DM: [open it](...)"
        would open Slack from the web app."""
        if "/archives/" not in text:
            return text

        def swap(m: re.Match) -> str:
            got = None if _ts._WEB_LINK_RE.search(m.group(2)) else _ts.link_target(m.group(2))
            row = self.store.locate(*got) if got else None
            if row is None:
                return m.group(0)
            return f"[{m.group(1)}]({self._permalink(row['channel'], row['thread_key'], row['id'])})"
        return _MD_LINK_RE.sub(swap, text)

    def relink(self) -> int:
        """Point the stored links to the primary's messages at their copies
        here (_local_links): the rows stored before this rewrite, and a
        pointer copied ahead of its card. How many messages changed."""
        n = 0
        for row in self.store.primary_links():
            text = self._local_links(row["text"] or "")
            if text != row["text"] and self.store.change_message(row["channel"], row["id"],
                                                                 "update", text=text):
                n += 1
        return n

    def _thread_for(self, channel: str, thread_ts: str | None) -> str | None:
        if not thread_ts:
            return None
        known = self.store.thread_of(channel, thread_ts)
        if known:
            return known
        return thread_ts if THREAD_KEY_RE.match(thread_ts) else None

    def thread_channel(self, thread_ts: str | None) -> str | None:
        """The channel that holds a thread, for a caller that has only the
        thread key (the bot delivering a staged job): a web key names no
        channel in its text. None when the store does not know it."""
        return self.store.thread_channel(thread_ts)

    def _channel_or_raise(self, channel: str) -> dict:
        row = self.store.channel(channel)
        if row is None:
            raise ChatError(f"channel_not_found: {channel}")
        return row

    def _canon(self, channel: str) -> str:
        """The channel's id now (WebStore.canonical): a reference the core
        kept from before the import of Zulip's history names the old id.
        A front end whose store is not open yet (one built only to notify)
        takes the id as given, and opens nothing."""
        store = self._store
        return store.canonical(channel) if store is not None else channel

    def _canon_ref(self, ref: MessageRef) -> MessageRef:
        channel = self._canon(ref.channel)
        return ref if channel == ref.channel else _replace(ref, channel=channel)

    def _ref(self, row: dict) -> MessageRef:
        return MessageRef(row["channel"], row["id"], row["thread_key"], row["posted_at"],
                          self._permalink(row["channel"], row["thread_key"], row["id"]))

    def _ensure_channel(self, channel: str) -> None:
        """A mirrored write to a channel the composite has not described yet
        makes a placeholder row, so nothing it mirrors is lost."""
        if self.store.channel(channel) is None:
            self.store.upsert_channel(channel, channel, "room")

    def _file_json(self, fid: str, name: str, mimetype: str, size: int,
                   url: str = "", *, data: bytes = b"") -> dict:
        """A message's file. A file kept here has its id and this server's
        url; one kept only on the primary has no id and the primary's url.
        With its bytes, a picture also gets its `width` and `height`
        (picture_size), read this once: the record keeps them."""
        if not fid:
            return {"id": "", "name": name, "url": url, "mimetype": mimetype, "size": int(size)}
        shown = picture_size(data) if mimetype.startswith("image/") else None
        return {"id": fid, "name": name,
                "url": f"{self.base_path}/api/files/{urllib.parse.quote(fid, safe='')}",
                "mimetype": mimetype, "size": int(size),
                **(dict(zip(("width", "height"), shown)) if shown else {})}

    # notifications (Web Push)

    def notify(self, title: str, body: str = "", url: str = "", tag: str = "", *,
               urgency: str = "normal", at: float | None = None, wait: bool = False,
               dedupe: bool = False, seq: int | None = None) -> dict:
        """Push a notification to every browser that turned them on: the
        title, the first line of `body`, and `url` to open on a tap. `tag`
        names the thread: one notification per tag on the device, and at
        most one push per thread in two minutes (web_push.Pusher.notify).
        `at` (a Unix time ahead) queues it for the worker; `wait` sends
        before returning. `seq` is the seq of the message it is for
        (_card_settled). With `dedupe` (a bot message's push, and an
        alert's through chat.direct.web_notify) a push that goes now is
        dropped when another `dedupe` push with the same text went in the
        last DEDUPE_S seconds, from any process (web_push_policy.fingerprint):
        an alert's own push after its direct message in the DM. An alert's
        push (an `alert:` or `watch:` tag) that goes or waits records the
        text it shows (`push_alert`), for the clear of a conversation that
        carries it (_clear_thread). Never raises: push is an extra, and a
        failure is logged."""
        if not web_push.AVAILABLE:
            return {"sent": 0, "push": "off"}
        try:
            now = time.time()
            key = ""
            if dedupe and (at is None or at <= now + 1):
                fp = web_push_policy.fingerprint(title, body)
                key = f"text:{fp}" if fp else ""
            if key and self.store.push_sent_within(key, now - web_push_policy.DEDUPE_S):
                return {"sent": 0, "skipped": "duplicate"}
            out = self.push.notify(title, body, url, tag, urgency=urgency, at=at, wait=wait,
                                   seq=seq)
            if key and (out.get("queued") or out.get("sent")):
                self.store.push_note(key, now)
            if web_push_policy.is_alert_tag(tag) and (out.get("queued") or out.get("sent")
                                                       or out.get("queued_for")):
                fp = web_push_policy.fingerprint(title, body)
                if fp:
                    self.store.alert_note(tag, fp, max(now, float(at or 0)))
            return out
        except Exception:
            log.exception("web chat: a push failed")
            return {"sent": 0, "error": "push failed"}

    def cancel_notify(self, tag: str) -> bool:
        """Drop the push queued under `tag`; never raises."""
        try:
            return web_push.AVAILABLE and self.push.cancel(tag)
        except Exception:
            log.exception("web chat: a queued push could not be cancelled")
            return False

    def _clear_thread(self, channel: str, thread_key: str, why: str, upto: int | None = None) -> None:
        """The thread is done with somewhere: the push queued for its tag is
        dropped, and each browser a push under the tag reached since the
        thread was last cleared, and whose page has not shown the thread
        since (push_seen), gets a clear, which closes the thread's
        notifications (sw.js); a push still on its way is stopped, or
        cleared after it (_clear_shown), but not one of a message later
        than `upto` (a seq). The budget and the browsers that get none
        are web_push.Pusher.clear's. Never a clear for a thread that
        notified nothing. An alert whose text a bot message of the thread
        carries (web_push_policy.alert_tags: the DM post of the alert) is
        cleared the same way, after the thread's own, within the same
        budget; a queued alert stays queued. `why` names the cause in the
        log line of a failure. Never raises."""
        if not web_push.AVAILABLE or not thread_key:
            return
        tag = self._push_tag({"channel": channel, "thread_key": thread_key})
        try:
            self.store.push_cancel(tag)
            alerts = web_push_policy.alert_tags(self.store, channel, thread_key)
            self._clear_shown(tag, upto)
            for t in alerts:
                self._clear_shown(t)
        except Exception:
            log.exception("web chat: %s did not clear the thread's notifications", why)

    def _owner_wrote(self, row: dict) -> None:
        """The owner wrote in a thread, in the web app or (mirrored) on the
        primary: the thread's notifications are cleared everywhere
        (_clear_thread). The thread's two-minute window holds: an answer
        right after the reply, while the owner is in the conversation, does
        not buzz again. The push on its way of a message after the reply
        goes out. Never raises."""
        self._clear_thread(row.get("channel") or "", row.get("thread_key") or "",
                           "the owner's reply", row.get("seq"))

    def _card_settled(self, before: dict | None, row: dict | None) -> None:
        """A card became a status line (`before` the stored row, `row` the
        changed one): the owner pressed a button here or on the primary, or
        the bot retired it. Its buttons are gone, so the notifications of
        its push (under the card's thread's tag, _push_card) are cleared
        everywhere. A status that changes again ("Sending...", then
        "Sent") clears nothing more, so a message the bot posts in the
        thread meanwhile keeps its notification. The push on its way of a
        message after the card (the new card this one was replaced with)
        goes out."""
        if before and row and before.get("kind") == "card" and row.get("kind") == "status":
            self._clear_thread(row["channel"], row["thread_key"], "a settled card", row["seq"])

    def web_seen(self, tag: str, endpoint: str = "", elsewhere: bool = True) -> bool:
        """The app shows the thread under `tag` (`<channel>/<thread key>`)
        and closed its notifications in its own browser. With `endpoint`
        (that browser's subscription; "" for a browser with push off) the
        bot owes that browser no clear for the thread (push_seen), but for
        a push still on its way there, which the page did not close. With
        `elsewhere` the owner is at that page, so the thread is cleared
        everywhere else (_clear_thread): each other browser a push under it
        reached gets a clear, and the push queued for it is dropped. True
        when `endpoint` was owed one."""
        channel, _, key = tag.partition("/")
        if channel and key:
            channel = self.store.canonical(channel)
            key = self.store.thread_of(channel, key) or key
            tag = self._push_tag({"channel": channel, "thread_key": key})
        owed = bool(endpoint) and self.store.push_seen(endpoint, tag)
        if elsewhere and tag == LIGHT_TAG:
            # The status sheet is open on some device: the light's
            # notification is done with everywhere.
            self._clear_tag(LIGHT_TAG, "the status sheet seen in the app")
        elif elsewhere and tag == HOME_TAG:
            # Today is in view on some device: a push about it that waits for
            # the end of quiet hours (a briefing on Today alone) is dropped,
            # and the one that showed is done with everywhere.
            self._clear_tag(HOME_TAG, "Today seen in the app")
        elif elsewhere:
            self._clear_thread(channel, key, "a thread seen in the app")
        return owed

    # scheduled posts (chat.direct.schedule_direct on the web chat alone)

    def schedule_post(self, channel: str, text: str, at: float) -> int:
        """Queue `text` as the bot's post in `channel` at `at` (a Unix time);
        the serving bot posts it when it is due (post_due). Its id, which
        cancel_scheduled_post takes. A writer-only copy queues it as well."""
        return self.store.post_defer(channel, text or "", float(at))

    def cancel_scheduled_post(self, post_id: int) -> bool:
        """Drop a queued post; False when it went out already or never was."""
        return self.store.post_cancel(int(post_id))

    def scheduled_posts(self) -> list[dict]:
        """The queued posts: id, channel, text, due_at, created_at."""
        return self.store.posts_queued()

    def post_due(self, now: float | None = None) -> int:
        """Post each scheduled post now due as the bot, each one a new
        thread; the number posted. One the bot was down for goes out when it
        is back. It carries no push of its own: the sender queues the push
        for the same moment (chat.direct.web_notify). A post whose channel
        is gone is dropped, with a log line. Never raises."""
        try:
            rows = self.store.post_claim_due(time.time() if now is None else now)
        except Exception as e:
            log.warning("web chat: reading the scheduled posts failed: %s", e)
            return 0
        posted = 0
        for row in rows:
            try:
                if self.store.channel(row["channel"]) is None:
                    log.warning("web chat: scheduled post %s dropped: channel %s is gone",
                                row["id"], row["channel"])
                    continue
                self.store.add_message(row["channel"], mid=None, thread_key=None, author=BOT,
                                       kind="message", text=self._out(row["text"]))
                posted += 1
            except Exception:
                log.exception("web chat: scheduled post %s failed", row["id"])
        return posted

    def app_url(self) -> str:
        """The web app's own address: public_url, else the base path."""
        return self._site() + "/"

    @staticmethod
    def _push_tag(row: dict) -> str:
        """A thread's notification tag: one notification per thread."""
        return f"{row['channel']}/{row['thread_key']}"

    def _quiet_end(self) -> float | None:
        """When the owner's quiet hours end (the host's `quiet_until`); None
        outside them, without the hook, or when it fails: the push then goes
        at once, as a chat post does when the quiet-hours gate fails."""
        if self.quiet_until is None:
            return None
        try:
            end = self.quiet_until()
            end = float(end) if end is not None else None
        except Exception:
            log.exception("web chat: the quiet hours could not be read; the push goes now")
            return None
        return end if end is not None and end > time.time() + 1 else None

    def _push_message(self, row: dict | None) -> None:
        """A new bot message pushes as web_push_policy says. A briefing's or
        a reply's push waits in the queue for the end of the owner's quiet
        hours (`notify_push.quiet` "queue"), as the push of that message,
        which is dropped if the owner reads it first. Where cards come in
        the conversation, a reply's push waits CARD_FOLLOWS_S the same way,
        for a card the turn posts under it (_card_notify takes its place).
        A writer-only copy (a command-line sender, which exits next) sends
        before returning."""
        if not row or row.get("author") != BOT or not web_push.AVAILABLE \
                or getattr(_PUSH_HOLD, "quiet", False):
            return
        try:
            push = web_push_policy.message_push(self.store, row, self.push_settings)
            if push is None:
                return
            url = self._permalink(row["channel"], row["thread_key"], row["id"])
            tag = self._push_tag(row)
            at = (self._quiet_end() if push.may_wait and self.push_settings.quiet == "queue"
                  else None)
            soon = (at is None and push.clause == "reply" and not self.writer_only
                    and self.cards_in_thread)
            if soon:
                at = time.time() + web_push_policy.CARD_FOLLOWS_S
            if at is not None:
                payload = self.push.payload(push.title, push.body, url, tag).decode("utf-8")
                self.store.push_defer(tag, at, payload, push.urgency, channel=row["channel"],
                                      seq=row.get("seq"))
                if soon:
                    self.push.wake(at)
                return
        except Exception:
            log.exception("web chat: the push policy failed for a message")
            return
        self.notify(push.title, push.body, url, tag, urgency=push.urgency,
                    wait=self.writer_only, dedupe=True, seq=row["seq"])

    def _push_card(self, row: dict | None, card: ConfirmationCard) -> None:
        """A new card that waits for a press is pushed at once, at high
        urgency: "A card to tap" (CARD_PUSH_TITLE), then the card's
        title. Never a field, a line or the body: they hold addresses and
        mail text, and a notification shows on a locked screen. Two cards
        with one title are two pushes: no text check. A note of something
        already done (`undo`: a close made at once, with Reopen) asks
        nothing and pushes nothing; nor does a card posted quietly(), and
        one posted inside one_push() waits for its batch's push."""
        if not row or card.undo or getattr(_PUSH_HOLD, "quiet", False):
            return
        held = getattr(_PUSH_HOLD, "batch", None)
        if held is not None:
            held.append((row, card))
            return
        self._card_notify(row, card)

    def _card_notify(self, row: dict, card: ConfirmationCard) -> None:
        """The card's push; a push still queued under its conversation's
        tag (the reply the card came under) is dropped, so the two buzz
        once."""
        tag = self._push_tag(row)
        self.cancel_notify(tag)
        self.notify(CARD_PUSH_TITLE, card.title or "A card to confirm",
                    self._permalink(row["channel"], row["thread_key"], row["id"]),
                    tag, urgency="high", wait=self.writer_only, seq=row["seq"])

    # messages

    def post(self, channel: str, text: str, *, thread_ts: str | None = None,
             unfurl: bool = True, origin: str = "") -> MessageRef:
        """Post as the bot. `origin`, a notifier's channel key (chat_notify),
        is recorded for the thread the post opens before the push policy
        reads it (store.note_origin).

        A text the bot already posted in the same thread within
        REPEAT_WINDOW_S, with no message of the owner's since, is dropped
        and logged; the earlier message's ref is returned, so a caller that
        reacts to it or edits it acts on the copy the owner sees. Every
        post to a thread passes here; cards (post_card) and files (upload)
        do not."""
        channel = self._canon(channel)
        self._channel_or_raise(channel)
        out = self._out(text)
        thread_key = self._thread_for(channel, thread_ts)
        with self._post_lock:
            earlier = (self.store.bot_repeat(channel, thread_key, out,
                                             time.time() - REPEAT_WINDOW_S)
                       if thread_key else None)
            if earlier is not None:
                log.info("web chat: a repeat of %s in %s/%s was not posted (%d characters)",
                         earlier["id"], channel, thread_key, len(out))
                return self._ref(earlier)
            row = self.store.add_message(channel, mid=None, thread_key=thread_key,
                                         author=BOT, kind="message", text=out)
        if origin:
            self.store.note_origin(channel, row["thread_key"], origin)
        self._push_message(row)
        return self._ref(row)

    def update(self, ref: MessageRef, text: str) -> bool:
        """Change a message's text. The bot's text is converted as post()
        converts it. A message of the owner's (the bot leaves a pasted
        sign-in address's code out of it) keeps his words as typed, as the
        host keeps them, and a text the row holds already writes nothing,
        so the row is not marked edited."""
        ref = self._canon_ref(ref)
        row = self.store.message(ref.channel, ref.id)
        if row is None:
            return False
        if row["author"] == OWNER:
            if row["text"] == _owner_text.keep(text or ""):
                return True
            return self.store.change_message(ref.channel, ref.id, "update",
                                             text=text or "") is not None
        return self.store.change_message(ref.channel, ref.id, "update",
                                         text=self._out(text)) is not None

    def react(self, channel: str, msg_id: str, status: Status | str) -> bool:
        channel = self._canon(channel)
        self.store.toggle_reaction(channel, msg_id, _status_name(status), True)
        return self.store.message(channel, msg_id) is not None

    def unreact(self, channel: str, msg_id: str, status: Status | str) -> bool:
        channel = self._canon(channel)
        self.store.toggle_reaction(channel, msg_id, _status_name(status), False)
        return self.store.message(channel, msg_id) is not None

    # cards

    @staticmethod
    def _card_json(card: ConfirmationCard) -> dict:
        """The card as the store keeps it: asdict, through JSON (tuples
        become lists), so a stored card compares equal to a fresh one. Its
        `passing` lines are left out: the store never holds them."""
        return json.loads(json.dumps({**asdict(card), "passing": []}))

    def _card_text(self, card: ConfirmationCard) -> str:
        return self._out(card.fallback_text or card.title or "")

    def post_card(self, channel: str, card: ConfirmationCard, *,
                  thread_ts: str | None = None) -> MessageRef:
        channel = self._canon(channel)
        self._channel_or_raise(channel)
        row = self.store.add_message(channel, mid=None,
                                     thread_key=self._thread_for(channel, thread_ts),
                                     author=BOT, kind="card", text=self._card_text(card),
                                     card=self._card_json(card))
        self._push_card(row, card)
        return self._ref(row)

    def card_fits(self, card: ConfirmationCard) -> bool:
        """The web app shows a card's whole body and quoted thread."""
        return True

    def update_card(self, ref: MessageRef, card: ConfirmationCard) -> bool:
        ref = self._canon_ref(ref)
        return self.store.change_message(ref.channel, ref.id, "card", kind="card",
                                         text=self._card_text(card),
                                         card=self._card_json(card)) is not None

    def replace_card_with_status(self, ref: MessageRef, text: str) -> bool:
        """The row becomes a `status` row; its text is the core's status line
        as written, which the app renders as card text. A card that settles
        so clears its notifications everywhere (_card_settled)."""
        ref = self._canon_ref(ref)
        before = self.store.message(ref.channel, ref.id)
        row = self.store.change_message(ref.channel, ref.id, "status", kind="status",
                                        text=text or "")
        self._card_settled(before, row)
        return row is not None

    def message_posted_at(self, ref: MessageRef) -> float | None:
        ref = self._canon_ref(ref)
        row = self.store.message(ref.channel, ref.id)
        return float(row["posted_at"]) if row and row["posted_at"] is not None else None

    # conversations and rooms

    def dm_channel(self, user_id: str) -> str:
        return DM_ID

    def is_dm(self, channel: str) -> bool:
        row = self.store.channel(self._canon(channel))
        return bool(row and row["kind"] == "dm")

    def channel_info(self, channel: str) -> ChannelInfo:
        channel = self._canon(channel)
        row = self.store.channel(channel)
        if row is None:
            return ChannelInfo(channel, "", is_private=False, is_member=False, exists=False)
        return ChannelInfo(channel, row["name"], is_private=True, is_member=True,
                           is_archived=row["archived"], is_dm=row["kind"] == "dm")

    def channel_members(self, channel: str) -> set[str] | None:
        return ({self.owner_id, self.bot_user_id} if self.store.channel(self._canon(channel))
                else None)

    def mention(self, channel: str) -> str:
        channel = self._canon(channel)
        row = self.store.channel(channel)
        name = (row or {}).get("name") or channel
        return f"[#{name}]({self.room_url(channel)})"

    def room_url(self, channel: str) -> str:
        return f"{self._site()}/#/{urllib.parse.quote(self._canon(channel), safe='')}"

    def _permalink(self, channel: str, thread_key: str, msg_id: str) -> str:
        q = urllib.parse.quote
        return f"{self._site()}/#/{q(channel, safe='')}/{q(thread_key, safe='')}/{q(msg_id, safe='')}"

    def permalink(self, channel: str, msg_id: str) -> str:
        channel = self._canon(channel)
        row = self.store.message(channel, msg_id)
        return self._permalink(channel, row["thread_key"] if row else msg_id, msg_id)

    def _inbound_of(self, row: dict, is_dm: bool, opens: bool) -> InboundMessage:
        """A stored message as the core reads history; `opens` is True for
        the first message of its thread."""
        f = row.get("file")
        files = [FileRef(name=f.get("name", ""), url=f.get("url", ""), id=f.get("id", ""),
                         mimetype=f.get("mimetype", ""))] if isinstance(f, dict) else []
        bot = row["author"] != OWNER
        return InboundMessage(
            channel=row["channel"], msg_id=row["id"], text=row["text"] or "",
            user_id=self.bot_user_id if bot else self.owner_id,
            posted_at=float(row["posted_at"] or 0.0), thread_key=row["thread_key"],
            is_reply=not opens, is_dm=is_dm, is_bot=bot, is_self=bot,
            subtype="file_share" if files else "", files=files,
            reply_count=int(row.get("reply_count") or 0), raw=row)

    def thread_replies(self, channel: str, thread_ts: str,
                       limit: int = 200, *, newest: bool = False) -> list[InboundMessage]:
        channel = self._canon(channel)
        key = self.store.thread_of(channel, thread_ts)
        if not key:
            return []
        dm = self.is_dm(channel)
        rows = self.store.thread(channel, key, limit, newest=newest)
        return [self._inbound_of(r, dm, i == 0) for i, r in enumerate(rows)]

    def _seq_of(self, channel: str, msg_id: str) -> int:
        row = self.store.message(channel, msg_id)
        if row:
            return int(row["seq"])
        m = re.fullmatch(r"w(\d+)", msg_id or "")
        return int(m.group(1)) if m else 0

    def recent_messages(self, channel: str, since_s: float,
                        limit: int = 200, *,
                        since_id: str | None = None) -> list[InboundMessage]:
        channel = self._canon(channel)
        after = self._seq_of(channel, since_id) if since_id else 0
        dm = self.is_dm(channel)
        return [self._inbound_of(r, dm, True)
                for r in self.store.parents(channel, since_s, after, limit)]

    def create_private_room(self, name: str, description: str = "") -> RoomRef:
        with self._rooms_lock:
            if any((c["name"] or "").lower() == (name or "").lower()
                   for c in self.store.channels()):
                raise RoomNameTaken(name)
            cid = f"r{self.store.next_number('channels', 'r')}"
            self.store.upsert_channel(cid, name, "room", False, description or "")
        return RoomRef(cid, name, self.room_url(cid))

    def invite(self, channel: str, user_id: str) -> None:
        """One owner, one bot: both are in every room already."""

    def set_description(self, channel: str, text: str) -> None:
        self.store.set_channel(self._canon(channel), description=text or "")

    def archive(self, channel: str) -> None:
        channel = self._canon(channel)
        row = self._channel_or_raise(channel)
        if row["archived"]:
            raise AlreadyArchived(channel)
        self.store.set_channel(channel, archived=True)

    def unarchive(self, channel: str) -> None:
        channel = self._canon(channel)
        row = self._channel_or_raise(channel)
        if not row["archived"]:
            raise NotArchived(channel)
        self.store.set_channel(channel, archived=False)

    def rename(self, channel: str, name: str) -> None:
        self._channel_or_raise(channel)
        with self._rooms_lock:
            if any(c["id"] != channel and (c["name"] or "").lower() == (name or "").lower()
                   for c in self.store.channels()):
                raise RoomNameTaken(name)
            self.store.set_channel(channel, name=name)

    def archived_map(self) -> dict[str, bool]:
        try:
            return {c["id"]: bool(c["archived"]) for c in self.store.channels()
                    if c["kind"] != "dm"}
        except sqlite3.Error:
            return {}

    # files

    @staticmethod
    def _mimetype(name: str, given: str = "") -> str:
        given = (given or "").split(";", 1)[0].strip().lower()
        if given and given != "application/octet-stream":
            return given
        return mimetypes.guess_type(name)[0] or "application/octet-stream"

    def upload(self, channel: str, path: str | Path, *, thread_ts: str | None = None,
               filename: str = "", title: str = "", comment: str = "") -> FileRef:
        channel = self._canon(channel)
        self._channel_or_raise(channel)
        p = Path(path)
        data = p.read_bytes()
        name = safe_name(filename or p.name)
        mimetype = self._mimetype(name)
        fid = self.store.add_file(None, channel, name, data, mimetype)["id"]
        fj = self._file_json(fid, name, mimetype, len(data), data=data)
        self.store.add_message(channel, mid=None, thread_key=self._thread_for(channel, thread_ts),
                               author=BOT, kind="file", text=self._out(comment), file=fj)
        return FileRef(name=name, url=fj["url"], id=fid, mimetype=mimetype, title=title)

    def _file_id(self, ref: FileRef) -> str:
        if ref.id and self.store.file(ref.id):
            return ref.id
        m = re.search(r"/api/files/([^/?#]+)$", ref.url or "")
        return urllib.parse.unquote(m.group(1)) if m else (ref.id or "")

    def download(self, ref: FileRef, dest_dir: str | Path) -> str | None:
        """Copy a stored file into dest_dir as <YYYYmmdd-HHMMSS>_<name>,
        through the application's writers (chat.files)."""
        row = self.store.file(self._file_id(ref))
        if not row or not row.get("path"):
            return None
        try:
            data = Path(row["path"]).read_bytes()
        except OSError as e:
            log.warning("web chat: stored file %s unreadable: %s", row["id"], e)
            return None
        dest = Path(dest_dir)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = dest / f"{stamp}_{_disk_name(ref.name or row['name'])}"
        if not (_files.make_dir(dest, 0o2775) and _files.replace_bytes(target, data, 0o664)):
            log.warning("web chat: download could not be saved to %s", target)
            return None
        return str(target)

    # LLM-facing

    def prompt_strings(self) -> dict[str, str]:
        return dict(self.PROMPT_STRINGS)

    def llm_tool_grants(self) -> str:
        return ""

    # windows (modals) a card button opens

    def new_modal_trigger(self) -> str:
        """A trigger for one click: open_modal takes a view only for a
        trigger minted here, and the app that clicked fetches it."""
        trigger = WEB_TRIGGER + secrets.token_urlsafe(16)
        now = time.time()
        with self._modals_lock:
            for k in [k for k, v in self._modals.items() if now - v["at"] > MODAL_TTL_S]:
                self._modals.pop(k, None)
            self._modals[trigger] = {"at": now, "view": None, "ready": threading.Event()}
        return trigger

    def open_modal(self, trigger_id: str, view: dict) -> bool:
        """Hold the view for the app whose click minted the trigger; one
        view per click."""
        with self._modals_lock:
            slot = self._modals.get(str(trigger_id or ""))
            if slot is None or slot["view"] is not None or not isinstance(view, dict):
                return False
            slot["view"] = view
        slot["ready"].set()
        return True

    def modal_done(self, trigger: str) -> None:
        """The core has handled the click: an app waiting for its window
        hears now that it opened none."""
        with self._modals_lock:
            slot = self._modals.get(trigger)
        if slot is not None:
            slot["ready"].set()

    def run_then_done(self, fn: Callable[[], None], trigger: str) -> None:
        try:
            fn()
        finally:
            self.modal_done(trigger)

    def modal_view(self, trigger: str, wait_s: float = MODAL_WAIT_S) -> dict | None:
        """The view the click opened, as the app shows it (no callback id
        or metadata), after waiting up to wait_s; None when it opened none."""
        with self._modals_lock:
            slot = self._modals.get(trigger)
        if slot is None:
            raise _HttpError(404, "no such window")
        slot["ready"].wait(wait_s)
        view = slot["view"]
        if view is None:
            return None
        return {k: v for k, v in view.items() if k not in ("private_metadata", "callback_id")}

    def modal_submit(self, trigger: str, given: Any) -> Callable[[], None] | None:
        """The owner saved a window: the values of its input blocks, in
        Slack's shape, checked against the stored view, as a ViewEvent. The
        callback id and metadata are the stored view's, never the browser's."""
        with self._modals_lock:
            slot = self._modals.get(trigger)
        view = slot["view"] if slot else None
        if view is None:
            raise _HttpError(404, "This window has closed. Press the button again.")
        given = given if isinstance(given, dict) else {}
        values: dict = {}
        for b in view.get("blocks") or []:
            el = b.get("element") or {}
            bid, aid = str(b.get("block_id") or ""), str(el.get("action_id") or "")
            if b.get("type") != "input" or not bid or not aid:
                continue
            row = given.get(bid)
            v = row.get(aid) if isinstance(row, dict) else None
            v = v if isinstance(v, str) else ""
            label = str((b.get("label") or {}).get("text") or "this field")
            if el.get("type") == "static_select":
                if v and v not in {str(o.get("value")) for o in el.get("options") or []}:
                    raise _HttpError(400, f"No such choice for {label}.")
                values[bid] = {aid: {"type": "static_select",
                                     "selected_option": {"value": v} if v else None}}
            elif el.get("type") == "datepicker":
                # the app's day field (dayPick): an ISO day, as Slack's datepicker gives it
                if v and not re.fullmatch(r"\d{4}-\d\d-\d\d", v):
                    raise _HttpError(400, f"Pick a day for {label}.")
                values[bid] = {aid: {"type": "datepicker", "selected_date": v or None}}
            else:
                if len(v) > MODAL_TEXT_MAX:
                    raise _HttpError(400, f"{label} is at most {MODAL_TEXT_MAX} characters.")
                values[bid] = {aid: {"type": str(el.get("type") or "plain_text_input"),
                                     "value": v}}
            if not v.strip() and not b.get("optional"):
                raise _HttpError(400, f"Fill in {label}.")
        with self._modals_lock:
            if self._modals.pop(trigger, None) is not slot:
                raise _HttpError(404, "This window has closed. Press the button again.")
        ev = ViewEvent(callback_id=str(view.get("callback_id") or ""), user_id=self.owner_id,
                       private_metadata=str(view.get("private_metadata") or ""),
                       values=values, raw={"source": "web"})
        if self.inbound is not None:
            self._hand_in(ev)
            return None
        return lambda: self._dispatch(ev)

    # shadow mode: the composite's writes, with the primary's ids

    def mirror_channel(self, id: str, name: str, kind: str, archived: bool = False, *,
                       description: str | None = None) -> dict:
        """Write a channel row as the primary describes it; a description
        not given keeps the stored one."""
        return self.store.upsert_channel(id, name, kind, archived, description)

    def mirror_backfilled(self, channel: str) -> dict | None:
        """The composite copied history into the channel quietly: one
        `channel` event, so an open app reads the channel's threads again.
        A pointer copied before its card's channel links here now."""
        try:
            self.relink()
        except Exception as e:
            log.warning("web chat: links to the primary not rewritten: %s", e)
        return self.store.touch_channel(channel)

    def _history_row(self, ref: MessageRef, *, author: str, kind: str, text: str,
                     file: dict | None = None) -> dict | None:
        """Store a message from the primary's past as a history row (no
        event, never unread). None when the row is stored already, or when
        the thread holds a newer message: the rows of a thread stay in time
        order, so a thread mirrored live before keeps its older history out."""
        if self.store.message(ref.channel, ref.id) is not None:
            return None
        key = ref.thread_key or ref.id
        newest = self.store.newest_in_thread(ref.channel, key)
        if newest is not None and ref.posted_at is not None and newest > float(ref.posted_at):
            return None
        try:
            return self.store.add_message(ref.channel, mid=ref.id, thread_key=key,
                                          author=author, kind=kind, text=text, file=file,
                                          posted_at=ref.posted_at, history=True)
        except sqlite3.IntegrityError:
            return None

    def _mirror_upsert(self, ref: MessageRef, event: str, *, author: str, kind: str,
                       text: str, card: dict | None = None, file: dict | None = None,
                       set_kind: bool = True, quiet: bool = False) -> dict | None:
        """Insert the message under the primary's ref, or bring the stored
        row in line and append `event` when anything changed. `kind` applies
        to a stored row only with set_kind. `quiet` stores a history row
        (_history_row) and leaves a stored row as it is."""
        self._ensure_channel(ref.channel)
        if quiet:
            return self._history_row(ref, author=author, kind=kind, text=text, file=file)
        row = self.store.message(ref.channel, ref.id)
        if row is None:
            try:
                return self.store.add_message(
                    ref.channel, mid=ref.id, thread_key=ref.thread_key or ref.id, author=author,
                    kind=kind, text=text, card=card, file=file, posted_at=ref.posted_at,
                    event="message" if event == "update" else event)
            except sqlite3.IntegrityError:
                row = self.store.message(ref.channel, ref.id)
                if row is None:
                    raise
        fields: dict[str, Any] = {}
        # The owner's row holds his words as the host keeps them
        # (owner_text.keep): the primary's echo of the same message, typed
        # text and all, is the same row, not an edit.
        kept = _owner_text.keep(text) if row["author"] == OWNER else text
        if row["text"] != kept:
            fields["text"] = text
        if set_kind and row["kind"] != kind:
            fields["kind"] = kind
        if card is not None and row["card"] != card:
            fields["card"] = card
        if file is not None and row["file"] != file:
            fields["file"] = file
        if not fields:
            return row
        return self.store.change_message(ref.channel, ref.id, event, **fields) or row

    def mirror_post(self, ref: MessageRef, text: str, author: str = BOT, *,
                    quiet: bool = False) -> dict | None:
        """Store a message the primary posted, under its ref. The bot's text
        is converted as post() converts it; the owner's is kept as typed.
        `quiet` copies history: no event, never unread, a stored row left as
        it is and None returned for it."""
        author = OWNER if author == OWNER else BOT
        out = self._out(text) if author == BOT else (text or "")
        out = self._local_links(out) if author == BOT else out
        new = self.store.message(ref.channel, ref.id) is None
        row = self._mirror_upsert(ref, "update", author=author, kind="message", text=out,
                                  set_kind=False, quiet=quiet)
        if new and row is not None and not quiet:
            self._push_message(row)
        return row

    def mirror_update(self, ref: MessageRef, text: str) -> dict:
        """Replace a stored message's text (a missing one is stored); an
        unchanged text writes nothing."""
        row = self.store.message(ref.channel, ref.id)
        author = row["author"] if row else BOT
        out = self._out(text) if author == BOT else (text or "")
        out = self._local_links(out) if author == BOT else out
        return self._mirror_upsert(ref, "update", author=author, kind="message", text=out,
                                   set_kind=False)

    def mirror_card(self, ref: MessageRef, card: ConfirmationCard) -> dict:
        """Store a card the primary posted or changed; a new one is pushed."""
        new = self.store.message(ref.channel, ref.id) is None
        row = self._mirror_upsert(ref, "card", author=BOT, kind="card",
                                  text=self._card_text(card), card=self._card_json(card))
        if new:
            self._push_card(row, card)
        return row

    def mirror_card_status(self, ref: MessageRef, text: str) -> dict:
        """Store the status line a card on the primary became (the owner
        pressed its button there or here, or the bot retired it); a card
        that settles so clears its notifications everywhere
        (_card_settled)."""
        before = self.store.message(ref.channel, ref.id)
        row = self._mirror_upsert(ref, "status", author=BOT, kind="status", text=text or "")
        self._card_settled(before, row)
        return row

    def mirror_reaction(self, channel: str, msg_id: str, status: Status | str, on: bool) -> bool:
        """True when the message is in the store (whether or not it changed)."""
        self.store.toggle_reaction(channel, msg_id, _status_name(status), bool(on))
        return self.store.message(channel, msg_id) is not None

    def mirror_file(self, ref: MessageRef, file: FileRef, author: str = BOT, *,
                    path: str | Path | None = None, text: str = "",
                    quiet: bool = False) -> dict | None:
        """Store a file message the primary posted. With `path` the bytes are
        kept too, under the primary's file id, and the web app downloads
        them from this server; without it the file has no id here and its
        link is the primary's absolute `file.url`. `quiet` is mirror_post's."""
        author = OWNER if author == OWNER else BOT
        if quiet and self.store.message(ref.channel, ref.id) is not None:
            return None
        fid = file.id or file.url or f"{ref.channel}:{ref.id}"
        name = safe_name(file.name)
        mimetype = self._mimetype(name, file.mimetype)
        kept = self.store.file(fid)
        if path is not None:
            data = Path(path).read_bytes()
            self.store.add_file(fid, ref.channel, name, data, mimetype)
            fj = self._file_json(fid, name, mimetype, len(data), data=data)
        elif kept:
            fj = self._file_json(fid, name, mimetype, int(kept["size"] or 0))
            had = (self.store.message(ref.channel, ref.id) or {}).get("file") or {}
            if had.get("id") == fid:  # the same picture again: the size its record has
                fj.update({k: had[k] for k in ("width", "height") if k in had})
        else:
            fj = self._file_json("", name, mimetype, 0, file.url)
        out = self._out(text) if author == BOT else (text or "")
        return self._mirror_upsert(ref, "file", author=author, kind="file", text=out, file=fj,
                                   quiet=quiet)

    # the owner's input from the web app

    def _dispatch(self, ev: Any) -> None:
        with self._dispatch_lock:
            try:
                if isinstance(ev, ActionEvent):
                    if not self.registry.dispatch_action(ev):
                        log.info("web chat: no handler for action %s", ev.action_id)
                elif isinstance(ev, ViewEvent):
                    if not self.registry.dispatch_view(ev):
                        log.info("web chat: no handler for window %s", ev.callback_id)
                else:
                    self.registry.dispatch_message(ev)
            except Exception:
                log.exception("web chat: a handler failed")

    def _hand_in(self, ev: Any) -> MessageRef | None:
        """Give the owner's input to the composite (shadow mode)."""
        with self._dispatch_lock:
            ref = self.inbound(ev) if self.inbound is not None else None
        return ref if isinstance(ref, MessageRef) else None

    def _target(self, channel: str, thread_key: str | None) -> tuple[dict, str | None]:
        ch = self.store.channel(channel)
        if ch is None:
            raise _HttpError(404, "no such channel")
        if ch["archived"]:
            raise _HttpError(400, "This room is archived. Bring it back from its menu to write here."
                             if ch["kind"] == "room" else "This place is archived.")
        key = None
        if thread_key:
            key = self.store.thread_of(channel, thread_key)
            if not key:
                raise _HttpError(404, "no such thread")
        return ch, key

    def _nonce_seen(self, nonce: str | None) -> dict | None:
        """The row a nonce already posted, or None. Old nonces are dropped."""
        now = time.time()
        for k in [k for k, (at, _row) in self._nonces.items() if now - at > NONCE_TTL_S]:
            self._nonces.pop(k, None)
        hit = self._nonces.get(nonce) if nonce else None
        return hit[1] if hit else None

    def _nonce_keep(self, nonce: str | None, row: dict) -> None:
        if nonce and isinstance(row, dict) and row.get("id"):
            self._nonces[nonce] = (time.time(), row)

    def _reroute(self, channel: str, thread_key: str | None) -> tuple[str, str | None]:
        """Where the owner's typed message or upload goes: (channel, thread
        key). Action requests (the DM) takes button presses only, so words
        posted there (by an app from before, or a script) start a new
        conversation in the EA channel. Standalone, the bot's line opens it
        and names the request it was written on, with that request's
        title, its first fields and a link, so the turn reads what the
        request held; the answer's thread key is that conversation's. In
        shadow mode the words go to the primary's EA channel as a new
        conversation. Anywhere else the words stay where they were posted."""
        ch = self.store.channel(channel)
        main = self.main_channel if self.store.channel(self.main_channel) else ""
        if not ch or ch["kind"] != "dm" or not main:
            return channel, thread_key
        if self.inbound is not None:
            return main, None
        line = "You wrote this on a card, which takes taps only, so it starts here."
        key = self.store.thread_of(channel, thread_key) if thread_key else None
        first = self.store.thread(channel, key, 1) if key else []
        if first:
            m = first[0]
            card = m.get("card") if isinstance(m.get("card"), dict) else {}
            title = _ts.plain(card.get("title") or m.get("text"), 80) or "a request"
            fields = "; ".join(
                f"{card_text.short(str(f.get('label') or ''), 30)}: "
                f"{card_text.short(str(f.get('value') or ''), 120)}"
                for f in (card.get("fields") or [])[:3] if isinstance(f, dict))
            line = (f"You wrote this about a card on Home: "
                    f"[{title.replace(']', ')')}]({self._permalink(channel, key, m['id'])})"
                    + (f". {fields}." if fields else "."))
        opener = self.store.add_message(main, mid=None, thread_key=None,
                                        author=BOT, kind="message", text=line)
        return main, opener["thread_key"]

    def web_message(self, channel: str, text: str, thread_key: str | None,
                    nonce: str | None = None, *, typed: str | None = None,
                    tap: bool = False) -> tuple[dict, Callable[[], None] | None]:
        """Store the owner's message and build its dispatch: (the stored
        message, a call to run once the reply is sent). A `nonce` the
        browser sent before answers the same row and dispatches nothing: a
        retry after a lost answer posts once. A hand-in the composite did
        not take (the bot is restarting) is a 503, so the browser tries
        again, never a silent "ok". `tap`: a canned text a tap sent (the
        app's mark), so none of it is his typed words; `typed`: the words
        he typed within `text` when a caller wraps them in its own (the
        core's owner_words reads both from `raw`). The dispatch carries
        `text` as typed; the store keeps it as the host keeps the owner's
        words (owner_text.keep)."""
        seen = self._nonce_seen(nonce)
        if seen is not None:
            return seen, None
        channel, key = self._reroute(channel, thread_key)
        ch, key = self._target(channel, key)
        raw: dict = {"source": "web"}
        if tap:
            raw["tap"] = True
        if typed is not None:
            raw["typed"] = str(typed)
        msg = InboundMessage(channel=channel, msg_id="", text=text, user_id=self.owner_id,
                             posted_at=time.time(), thread_key=key, is_reply=bool(key),
                             is_dm=ch["kind"] == "dm", raw=raw)
        if self.inbound is not None:
            ref = self._hand_in(msg)
            if ref is None:
                raise _HttpError(503, f"{_names.assistant()} did not take the message (restarting?). Sent again in a moment.")
            self.note_owner_post(ref.channel, ref.id)
            row = self.store.message(ref.channel, ref.id) or self.mirror_post(ref, text, OWNER)
            self._nonce_keep(nonce, row)
            return row, None
        row = self.store.add_message(channel, mid=None, thread_key=key, author=OWNER,
                                     kind="message", text=text)
        self._nonce_keep(nonce, row)
        msg.msg_id, msg.thread_key, msg.posted_at = row["id"], row["thread_key"], row["posted_at"]
        return row, lambda: self._dispatch(msg)

    def web_upload(self, channel: str, files: list[tuple[str, bytes, str]], text: str,
                   thread_key: str | None,
                   nonce: str | None = None, *,
                   intake: bool = False) -> tuple[dict, Callable[[], None] | None]:
        """Store the owner's upload of one file or several, each (name,
        bytes, type), and build its dispatch, as web_message: the first
        file's row carries the text, each other file is a row of its own
        after it in the same thread, and the core gets one message with
        every file. The answer is the first row; the stream brings the
        others. `intake`: a drop with no conversation chosen (web_intake),
        marked `raw["intake"]` for the core."""
        seen = self._nonce_seen(nonce)
        if seen is not None:
            return seen, None
        channel, key = self._reroute(channel, thread_key)
        ch, key = self._target(channel, key)
        named = [(safe_name(name, "upload"), data, mt) for name, data, mt in files]
        files = [(name, data, self._mimetype(name, mt)) for name, data, mt in named]
        raw: dict = {"source": "web"}
        if intake:
            raw["intake"] = True
        msg = InboundMessage(channel=channel, msg_id="", text=text, user_id=self.owner_id,
                             posted_at=time.time(), thread_key=key, is_reply=bool(key),
                             is_dm=ch["kind"] == "dm", subtype="file_share",
                             raw=raw)
        if self.inbound is not None:
            row = self._upload_shadow(msg, files, text)
            self._nonce_keep(nonce, row)
            return row, None
        rows: list[dict] = []
        for name, data, mimetype in files:
            fid = self.store.add_file(None, channel, name, data, mimetype)["id"]
            fj = self._file_json(fid, name, mimetype, len(data), data=data)
            rows.append(self.store.add_message(
                channel, mid=None, author=OWNER, kind="file", file=fj,
                thread_key=rows[0]["thread_key"] if rows else key, text="" if rows else text))
            msg.files.append(FileRef(name=name, url=fj["url"], id=fid, mimetype=mimetype))
        first = rows[0]
        self._nonce_keep(nonce, first)
        msg.msg_id, msg.thread_key, msg.posted_at = first["id"], first["thread_key"], first["posted_at"]
        return first, lambda: self._dispatch(msg)

    @property
    def main_channel(self) -> str:
        """The EA channel's id: `main` standalone. In shadow mode it is the
        primary's channel, from the composite (`main_of`), never from the
        store's rows: the store may keep a standalone `main` row or the rows
        of an earlier primary channel, and the primary knows only its own."""
        if self.inbound is not None and self.main_of is not None:
            try:
                return self.main_of() or self._main_channel
            except Exception:
                return self._main_channel
        return self._main_channel  # standalone: no store read

    @main_channel.setter
    def main_channel(self, value: str) -> None:
        self._main_channel = value

    def web_intake(self, files: list[tuple[str, bytes, str]], text: str,
                   nonce: str | None = None) -> tuple[dict, Callable[[], None] | None]:
        """A drop with no conversation chosen (POST /api/intake): the files
        start a new conversation in the EA channel, as an upload there
        would, marked for the core as an intake (`raw["intake"]`), which
        files each one by its content and answers in that conversation. In
        shadow mode the mark does not cross to the primary, so the files
        arrive there as an ordinary upload. 503 with no EA channel."""
        main = self.main_channel if self.store.channel(self.main_channel) else ""
        if not main:
            raise _HttpError(503, "There is no EA channel to file into yet.")
        return self.web_upload(main, files, text, None, nonce, intake=True)

    def _upload_shadow(self, msg: InboundMessage, files: list[tuple[str, bytes, str]],
                       text: str) -> dict:
        """Shadow mode: the bytes of each file wait in a temp file, their
        paths in msg.raw["paths"] (the first also in msg.raw["path"]),
        while the composite uploads them to the primary; the first file's
        row keeps its bytes under the primary's file id, and the composite
        writes the others' rows with theirs."""
        incoming = self.store.files_dir / "incoming"
        incoming.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmps: list[Path] = []
        name, data, mimetype = files[0]
        try:
            for _n, body, _t in files:
                tmps.append(incoming / secrets.token_hex(12))
                _write_private(tmps[-1], body)
            msg.raw["path"], msg.raw["paths"] = str(tmps[0]), [str(t) for t in tmps]
            msg.files = [FileRef(name=n, mimetype=t) for n, _d, t in files]
            ref = self._hand_in(msg)
            if ref is None:
                return {"ok": True}
            self.note_owner_post(ref.channel, ref.id)
            row = self.store.message(ref.channel, ref.id)
            if row is None:
                return self.mirror_file(ref, FileRef(name=name, mimetype=mimetype,
                                                     id=f"{ref.channel}:{ref.id}"),
                                        OWNER, path=tmps[0], text=text)
            f = row.get("file")
            if isinstance(f, dict) and not (f.get("id") and self.store.file(f["id"])):
                fid = f.get("id") or f"{ref.channel}:{ref.id}"
                self.store.add_file(fid, ref.channel, name, data, mimetype)
                row = self.store.change_message(
                    ref.channel, ref.id, "file",
                    file=self._file_json(fid, name, mimetype, len(data), data=data)) or row
            return row
        finally:
            for tmp in tmps:
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def web_action(self, channel: str, msg_id: str, action_id: str,
                   selected: str = "", text: str = "",
                   trigger_id: str = "", proof: Any = None,
                   grant: dict | None = None) -> Callable[[], None] | None:
        """Check a click against the stored card and build its ActionEvent;
        the value is the one stored with the card, never the browser's.
        `text` is the owner's line, kept only for an action the card
        stored with `ask`. A click that needs the owner's device to sign
        (self.proof) is answered 428 with the request; the app sends the
        click again with the device's answer in `proof`. What the hook
        grants the app (a day pass) is put in `grant` for the HTTP answer
        and kept nowhere here."""
        row = self.store.message(channel, msg_id)
        if row is None or row["kind"] not in ("card", "status") or not row["card"]:
            raise _HttpError(404, "no such card")
        if row["kind"] == "status":
            raise _HttpError(400, "the card is already answered")
        card = row["card"]
        value: Any = ""
        source = "button"
        action = next((a for a in card.get("actions") or [] if a.get("id") == action_id), None)
        select = card.get("select") or {}
        if action is not None:
            value = action.get("value", "")
            selected = ""
            text = action_text(text) if action.get("ask") else ""
            if action.get("date"):
                text = _picked_day(text, action["date"])
        elif select and select.get("id") == action_id:
            if selected not in {str(o[1]) for o in select.get("options") or [] if len(o) > 1}:
                raise _HttpError(400, "no such option")
            source, text = "select", ""
        else:
            raise _HttpError(400, "no such action")
        ev = ActionEvent(action_id=action_id, user_id=self.owner_id,
                         card=MessageRef(channel, msg_id, row["thread_key"], row["posted_at"]),
                         value=value, source=source, selected=selected,
                         block_id=str(card.get("block_id") or ""), raw={"source": "web"},
                         text=text, trigger_id=trigger_id)
        if self.proof is not None:
            try:
                said = self.proof(ev, proof if isinstance(proof, dict) else None) or {}
            except ValueError as e:
                raise _HttpError(403, str(e)[:300] or "The passkey was not accepted.") from None
            if said.get("ask"):
                raise _HttpError(428, "Confirm this send on your device.", extra={"proof": said["ask"]})
            if said.get("ended"):
                raise _HttpError(428, "Confirm this send on your device.", extra={"pass_ended": True})
            if grant is not None and isinstance(said.get("grant"), dict):
                grant.update(said["grant"])
        if self.inbound is not None:
            self._hand_in(ev)
            return None
        return lambda: self._dispatch(ev)

    # the owner renames, archives and brings back a room from the web app

    def _room_of(self, channel: str) -> dict:
        """The room a rename or an archive names: 404 for none, 400 for one
        of the fixed places (the EA channel, the DM, Scheduling, digests)."""
        ch = self.store.channel(channel)
        if ch is None:
            raise _HttpError(404, "no such room")
        if ch["kind"] != "room":
            raise _HttpError(400, "Only a room can be renamed or archived.")
        return ch

    @staticmethod
    def _room_name(name: Any) -> str:
        """The name as the owner typed it, its spaces collapsed and a leading
        '#' dropped; 400 for an empty, long or unprintable one."""
        if not isinstance(name, str):
            raise _HttpError(400, "Type a name for the room.")
        name = " ".join(name.split()).lstrip("#").strip()
        if not name:
            raise _HttpError(400, "Type a name for the room.")
        if len(name) > ROOM_NAME_MAX:
            raise _HttpError(400, f"A room name is at most {ROOM_NAME_MAX} characters.")
        if any(unicodedata.category(c)[0] == "C" for c in name):
            raise _HttpError(400, "A room name has only letters, digits, spaces and punctuation.")
        return name

    def _room_admin(self, kind: str, channel: str, **payload: Any) -> None:
        """Shadow mode: hand a rename or an archive to the composite, which
        makes it on the primary and writes the row here. Its refusals, as
        the app shows them."""
        try:
            with self._dispatch_lock:
                self.inbound(kind, channel=channel, **payload)
        except RoomNameTaken:
            raise _HttpError(409, "Another room has that name.") from None
        except NotSupported as e:
            raise _HttpError(400, str(e)[:300] or "This chat app cannot do that.") from None
        except ChatError as e:
            log.warning("web chat: the %s of %s failed: %s", kind, channel, e)
            raise _HttpError(502, "Your chat server did not take the change. "
                                  "The room is as it was.") from None

    def web_rename(self, channel: str, name: Any) -> tuple[dict, Callable[[], None] | None]:
        """Rename a room the owner names: (its row, a call to run once the
        answer is sent). The call hands the core a `channel_rename`, as Slack
        does, so the room registry and the owner's record follow.
        In shadow mode the composite renames it on the primary and tells the
        core itself."""
        ch = self._room_of(channel)
        name = self._room_name(name)
        if name == ch["name"]:
            return ch, None
        if self.inbound is not None:
            self._room_admin("rename", channel, name=name)
            return self.store.channel(channel) or ch, None
        try:
            self.rename(channel, name)
        except RoomNameTaken:
            raise _HttpError(409, "Another room has that name.") from None
        msg = InboundMessage(channel=channel, msg_id="", text="", user_id=self.owner_id,
                             posted_at=time.time(), subtype="channel_rename", new_name=name,
                             raw={"source": "web"})
        return self.store.channel(channel) or ch, lambda: self._dispatch(msg)

    def web_archive(self, channel: str, archived: bool) -> dict:
        """Archive a room, or bring it back: its row. A room in that state
        already is answered as it is. The bot's room hygiene reads the flag
        (archived_map) and takes a room archived here as the owner's."""
        ch = self._room_of(channel)
        if bool(ch["archived"]) == archived:
            return ch
        if self.inbound is not None:
            self._room_admin("archive", channel, archived=archived)
        else:
            try:
                (self.archive if archived else self.unarchive)(channel)
            except (AlreadyArchived, NotArchived):
                pass
        return self.store.channel(channel) or ch

    def web_color(self, channel: str, color: Any) -> dict:
        """Give a room one of ROOM_COLORS: its row, sent to every open app as
        a `channel` event. The color is this app's alone: in shadow mode the
        primary is not told."""
        ch = self.store.channel(channel)
        if ch is None:
            raise _HttpError(404, "There is no such place.")
        if ch["kind"] != "room":
            raise _HttpError(400, "Only a room has a color.")
        color = str(color or "").strip().upper()
        if color not in ROOM_COLORS:
            raise _HttpError(400, "Pick one of the colors in the room's menu.")
        return self.store.set_color(channel, color) or ch

    def web_pin(self, channel: str, pinned: Any) -> dict:
        """Pin a room to the top bar (the project explorer's pin), or let it
        go: its row, sent to every open app as a `channel` event. Kept where
        the room's color is, this app's alone."""
        ch = self.store.channel(channel)
        if ch is None:
            raise _HttpError(404, "There is no such place.")
        if ch["kind"] != "room":
            raise _HttpError(400, "Only a project can be pinned.")
        if not isinstance(pinned, bool):
            raise _HttpError(400, "pinned is true or false.")
        return self.store.set_pinned(channel, pinned) or ch

    def web_mute(self, channel: str, muted: bool) -> dict:
        """Mute a channel, or unmute it: its row. A muted channel's unread
        count adds nothing to the app's menu badge or tab title, and the
        channel keeps its place in the drawer. The EA channel and the DM
        refuse. The mute is this app's alone: in shadow mode the primary
        is not told."""
        ch = self.store.channel(channel)
        if ch is None:
            raise _HttpError(404, "There is no such place.")
        if ch["kind"] in MUTE_FIXED:
            raise _HttpError(400, f"Ask {_names.assistant()} and the cards to tap cannot be muted.")
        if bool(ch["muted"]) == muted:
            return ch
        return self.store.set_channel(channel, muted=muted) or ch

    # the owner's edits, removals and reactions. They change this store
    # alone: in shadow mode the primary keeps the message as it was sent
    # (the composite takes messages, clicks and room changes, not these;
    # ChatFrontend has no verb to remove a message, and a reaction there
    # would be the bot's, among the status marks). A turn that started on
    # a message goes on; the bot's later turns read the thread as it is now.

    def _own_text(self, channel: str, msg_id: str, verb: str) -> dict:
        """The owner's own text message, open to `verb` (change or remove)
        in its first EDIT_WINDOW_S seconds."""
        row = self.store.message(channel, msg_id)
        if row is None:
            raise _HttpError(404, "no such message")
        if row["author"] != OWNER:
            raise _HttpError(403, f"You can {verb} only your own messages.")
        if row["kind"] != "message":
            raise _HttpError(400, f"You can {verb} only a text message.")
        if not row["deleted"] and time.time() - float(row["posted_at"] or 0) > EDIT_WINDOW_S:
            raise _HttpError(409, f"You can {verb} a message only in its first "
                                  f"{EDIT_WINDOW_S // 60} minutes.")
        return row

    def web_edit(self, channel: str, msg_id: str, text: str) -> dict:
        """The owner's new text for their own message (store.owner_edit)."""
        row = self._own_text(channel, msg_id, "change")
        if row["deleted"]:
            raise _HttpError(409, "This message was removed.")
        return self.store.owner_edit(channel, msg_id, text) or row

    def web_remove(self, channel: str, msg_id: str) -> dict:
        """The owner removes their own message (store.owner_remove); a
        removed one answers as it is."""
        row = self._own_text(channel, msg_id, "remove")
        return row if row["deleted"] else self.store.owner_remove(channel, msg_id) or row

    def set_turn_control(self, channel: str, msg_id: str, run_id: str, active: bool) -> dict | None:
        channel = self._canon(channel)
        return self.store.toggle_reaction(channel, msg_id, TURN_CONTROL_PREFIX + run_id, active)

    def mark_turn_cancelled(self, channel: str, msg_id: str) -> None:
        self.store.toggle_reaction(self._canon(channel), msg_id, TURN_CANCELLED, True)

    def turn_was_cancelled(self, channel: str, msg_id: str) -> bool:
        row = self.store.message(self._canon(channel), msg_id)
        return bool(row and TURN_CANCELLED in row["reactions"])

    def web_cancel_turn(self, channel: str, msg_id: str, run_id: str) -> dict:
        row = self.store.message(channel, msg_id)
        if row is None:
            raise _HttpError(404, "no such message")
        if row["author"] != OWNER:
            raise _HttpError(403, "You can stop only your own requests.")
        if not self.cancel_turn or TURN_CONTROL_PREFIX + run_id not in row["reactions"]:
            return {"stopped": False}
        stopped = self.cancel_turn(channel, msg_id, run_id)
        if stopped:
            self.mark_turn_cancelled(channel, msg_id)
        self.set_turn_control(channel, msg_id, run_id, False)
        return {"stopped": stopped}

    def web_react(self, channel: str, msg_id: str, emoji: str) -> dict:
        """Toggle one of the owner's reactions (OWNER_REACTIONS, by name or
        by glyph) on any message that is not removed."""
        name = next((n for n, g in OWNER_REACTIONS.items() if emoji in (n, g, g.rstrip("️"))),
                    None)
        if name is None:
            raise _HttpError(400, "emoji is one of " + ", ".join(OWNER_REACTIONS))
        row = self.store.message(channel, msg_id)
        if row is None:
            raise _HttpError(404, "no such message")
        if row["deleted"]:
            raise _HttpError(409, "This message was removed.")
        return self.store.toggle_owner_reaction(channel, msg_id, name) or row


def _peer_cap(value: Any) -> int:
    """The web block's `peer_connections`: a whole number from 0 (no cap
    per peer) to MAX_CONNECTIONS; MAX_PEER_CONNECTIONS when unset or not
    one."""
    if isinstance(value, int) and not isinstance(value, bool):
        n = value
    elif isinstance(value, str) and value.strip().isdigit():
        n = int(value)
    else:
        return MAX_PEER_CONNECTIONS
    return n if 0 <= n <= MAX_CONNECTIONS else MAX_PEER_CONNECTIONS


class _Server(http.server.ThreadingHTTPServer):
    """One thread per connection, at most MAX_CONNECTIONS at once, and at
    most `max_per_peer` from one address other than loopback: one more is
    closed at once, so a flood of connections cannot use up the process's
    threads, and one client cannot hold every slot."""
    daemon_threads = True
    allow_reuse_address = True
    frontend: WebFrontend

    def __init__(self, addr: tuple, handler: type,
                 max_connections: int = MAX_CONNECTIONS,
                 max_per_peer: int = MAX_PEER_CONNECTIONS) -> None:
        super().__init__(addr, handler)
        self._slots = threading.BoundedSemaphore(max_connections)
        self.max_per_peer = max_per_peer
        self._peers: dict[str, int] = {}
        self._peers_lock = threading.Lock()
        self._peer_warned = 0.0

    def server_bind(self) -> None:
        """HTTPServer's own bind looks up the name of its address, which
        nothing here reads and which can take half a minute."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def _peer(self, client_address: Any) -> str | None:
        """The address a per-peer count is kept for; None for loopback (the
        relay client, tailscale serve, a proxy on this machine) or with no
        cap."""
        host = str(client_address[0]) if client_address else ""
        if not self.max_per_peer or host in LOOPBACK:
            return None
        return host

    def _take_peer(self, peer: str | None) -> bool:
        if peer is None:
            return True
        with self._peers_lock:
            n = self._peers.get(peer, 0)
            if n >= self.max_per_peer:
                now = time.monotonic()
                if now - self._peer_warned >= 60:
                    self._peer_warned = now
                    log.warning("web chat: %s holds %d connections, the most one address may; "
                                "closing more from it", peer, n)
                return False
            self._peers[peer] = n + 1
        return True

    def _drop_peer(self, peer: str | None) -> None:
        if peer is None:
            return
        with self._peers_lock:
            n = self._peers.get(peer, 0) - 1
            if n > 0:
                self._peers[peer] = n
            else:
                self._peers.pop(peer, None)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        peer = self._peer(client_address)
        if not self._take_peer(peer):
            self._slots.release()
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._drop_peer(peer)
            self._slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._drop_peer(self._peer(client_address))
            self._slots.release()


class _Server6(_Server):
    address_family = socket.AF_INET6


class _UnixServer(_Server):
    """The same server on a Unix socket, for tailscale serve's `unix:`
    target. Every connection is UNIX_PEER to the handler, and no per-peer
    cap applies (each comes from the daemon)."""
    address_family = socket.AF_UNIX
    allow_reuse_address = False

    def __init__(self, path: str, handler: type) -> None:
        super().__init__(path, handler, max_per_peer=0)  # type: ignore[arg-type]

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", 0

    def get_request(self) -> tuple:
        conn, _addr = self.socket.accept()
        return conn, UNIX_PEER



# The relay's copy of the app, probed once per RELAY_APP_TTL seconds: a relay
# installed without `--with-app` answers "not found" at its root, and a
# phone sent there would see that error instead of the app.
RELAY_APP_TTL = 600.0
_relay_app_seen: dict[str, tuple[float, bool]] = {}


def relay_serves_app(relay_url: str, *, now: float | None = None) -> bool:
    if not relay_url:
        return False
    now = time.time() if now is None else now
    hit = _relay_app_seen.get(relay_url)
    if hit and now - hit[0] < RELAY_APP_TTL:
        return hit[1]
    from .relay_client import relay_app_url
    ok = False
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        req = urllib.request.Request(relay_app_url(relay_url) + "index.html", method="GET",
                                     headers={"User-Agent": "tacitus-web-chat"})
        with opener.open(req, timeout=3) as r:
            ok = r.status == 200 and "text/html" in (r.headers.get("Content-Type") or "")
    except Exception:
        ok = False
    _relay_app_seen[relay_url] = (now, ok)
    return ok


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


class _Handler(http.server.BaseHTTPRequestHandler):
    server_version = "Tacitus"
    sys_version = ""
    server: _Server
    # Socket reads and writes; a stalled client is dropped. An event
    # stream writes a comment every ping_s seconds, well inside it.
    timeout = HANDLER_TIMEOUT_S

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("web chat %s: " + fmt, self.client_address[0], *args)

    @property
    def fe(self) -> WebFrontend:
        return self.server.frontend

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PATCH(self) -> None:
        self._route("PATCH")

    def do_DELETE(self) -> None:
        self._route("DELETE")

    # responses

    def _common_headers(self) -> None:
        for k, v in COMMON_HEADERS:
            self.send_header(k, v)

    def _send(self, status: int, body: bytes, ctype: str,
              headers: tuple[tuple[str, str], ...] = ()) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._common_headers()
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def _json(self, status: int, obj: Any, headers: tuple[tuple[str, str], ...] = ()) -> None:
        self._send(status, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8",
                   (("Cache-Control", "no-store"), *headers))

    # routing

    def _route(self, method: str) -> None:
        after = None
        self._body_read = False
        self._drain_limit = MAX_DRAIN_BYTES
        try:
            parts = urllib.parse.urlsplit(self.path)
            base = self.fe.base_path
            path = parts.path
            if self.client_address == UNIX_PEER and base and path != base \
                    and not path.startswith(base + "/"):
                # tailscale serve's `--set-path` may take its path off before
                # a `unix:` target: the request is under the base path still.
                path = base + (path if path.startswith("/") else "/" + path)
            if base and path == base:
                loc = base + "/" + (f"?{parts.query}" if parts.query else "")
                self._send(301, b"", "text/plain", (("Location", loc),))
                return
            if not path.startswith(base + "/"):
                raise _HttpError(404, "not found")
            rest = path[len(base):]
            if rest == "/" + web_bundle.MANIFEST_NAME and method == "GET":
                self._manifest()
            elif rest == "/api" or rest.startswith("/api/"):
                segs = [urllib.parse.unquote(s) for s in rest.split("/")[2:]]
                query = urllib.parse.parse_qs(parts.query)
                after = self._api(method, segs, query)
            elif method == "GET" and rest in ("/", "/index.html") and self._navigation() and (
                    to := self.fe.canonical_page(self._host(), rest, parts.query)):
                # The app's page asked for by another name of this server: the
                # install's one address, before the app loads.
                self._send(302, b"", "text/plain", (("Location", to), ("Cache-Control", "no-store")))
                return
            elif method == "GET":
                self._static(rest)
            else:
                raise _HttpError(404, "not found")
        except _HttpError as e:
            self._drain()
            self._json(e.status, {"error": e.message, **({"hint": e.hint} if e.hint else {}), **e.extra})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            log.exception("web chat: %s %s failed", method, self.path)
            try:
                self._json(500, {"error": "internal error"})
            except OSError:
                pass
        self.close_connection = True
        if after is not None:
            after()

    def _api(self, method: str, segs: list[str], query: dict) -> Callable[[], None] | None:
        if segs == ["pair"]:
            self._drain_limit = MAX_PAIR_BYTES
        self._check_host()
        self._check_fetch_site()
        if method != "GET":
            self._check_origin()
        relayed = self.headers.get("X-Tacitus-Relay") is not None \
            or self.headers.get(OWNER_DEVICE_HEADER) is not None
        if segs and segs[0] in ("pair", "relay") and relayed and segs != ["relay", "attest"] \
                and not self._relayed_owner_route(method, segs):
            # The relay client forwards none of these but the relayed owner
            # routes, from an approved own-origin phone; this is the second
            # lock. A phone's attestation of its app reaches the bot too.
            raise _HttpError(403, "pairing and relay devices are managed in the owner's own web chat")
        if method == "POST" and segs == ["pair"]:
            self._pair()
            return None
        if not self._is_owner():
            raise _HttpError(401, "not the owner", self._denied_hint)
        if method == "POST" and segs == ["pair", "code"]:
            self._pair_code()
            return None
        if method == "GET" and segs == ["pair", "devices"]:
            self._json(200, self.fe.paired_browsers(self._pair_device),
                       (("Cache-Control", "no-store"),))
            return None
        if method == "POST" and segs == ["pair", "devices", "remove"]:
            did = self._read_json(MAX_PAIR_BYTES).get("device")
            if self._pair_device and isinstance(did, str) \
                    and did not in self.fe.store.pair_device_family(self._pair_device):
                # A browser paired with a code signs itself out, and what was
                # paired from it; never another browser.
                self._refuse_code_paired("remove another browser")
            gone = self.fe.remove_paired_browser(did) if isinstance(did, str) and did else []
            if not gone:
                raise _HttpError(404, "no such paired browser")
            self._json(200, {"removed": gone})
            return None
        fe, store = self.fe, self.fe.store
        n = len(segs)
        if n >= 2 and segs[0] in ("channels", "cards", "threads", "messages"):
            # A link from before the import of Zulip's history names its
            # channel by the old id.
            segs[1] = store.canonical(segs[1])
        if method == "GET":
            if segs == ["me"]:
                apps = fe.app_addresses()
                self._json(200, {"owner": fe.owner_id, "bot": fe.bot_user_id,
                                 "public_url": fe.public_url or None,
                                 "base_path": fe.base_path, "push": web_push.AVAILABLE,
                                 "relay": fe.relay is not None,
                                 "card_actions": self._relay_cards_allowed(),
                                 **self._owner_routes(),
                                 "bundle": fe.bundle_hash(),
                                 "rooms": fe.rooms_on(),
                                 "claude": fe.claude_on(),
                                 "settings": sorted(fe.settings_pages),
                                 "light": fe.light is not None,
                                 "home": fe.home is not None,
                                 "one_list": fe.one_list,
                                 "apps": list(apps.values()),
                                 **({"passkeys": keys} if (keys := fe.passkey_addresses(apps)) else {}),
                                 "brand": fe.brand()})
                return None
            if n == 2 and segs[0] == "modals":
                # The window a card click opened, once the core opens it.
                self._json(200, {"modal": fe.modal_view(segs[1])})
                return None
            if segs == ["push", "vapid"]:
                self._json(200, {"key": self._pusher().vapid.public_key})
                return None
            if segs == ["bundle"]:
                # The signed manifest, for an app that reaches the bot through the relay.
                self._manifest()
                return None
            if n >= 2 and segs[0] == "app":
                self._app_file("/".join(segs[1:]))
                return None
            if segs == ["push", "subscriptions"]:
                pusher = self._pusher()
                pusher.prune()
                self._json(200, pusher.store.push_list())
                return None
            if segs == ["channels"]:
                hidden, projects = fe.hidden_channels(), fe.projects_of_rooms()
                backstage = fe.diagnostic_channels()
                self._json(200, [{**c, **({"hidden": True} if c["id"] in hidden else {}),
                                  **({"diagnostic": True} if c["id"] in backstage else {}),
                                  **({"project": projects[c["id"]]} if c["id"] in projects else {})}
                                 for c in store.channels()])
                return None
            if n == 3 and segs[0] == "channels" and segs[2] == "threads":
                self._need_channel(segs[1])
                limit = self._int(query, "limit", 50, 1, 200)
                before = self._int(query, "before", None, 0, None)
                self._json(200, fe.named(store.threads(segs[1], limit, before)))
                return None
            if segs == ["everything"]:
                limit = self._int(query, "limit", 50, 1, 200)
                before = self._int(query, "before", None, 0, None)
                out = store.everything(limit, before, hidden=fe.diagnostic_channels())  # in any mode
                fe.named(out["threads"])
                fe.named(out["active"])
                self._json(200, out)
                return None
            if n == 4 and segs[0] == "channels" and segs[2] == "threads":
                self._need_channel(segs[1])
                key = store.thread_of(segs[1], segs[3])
                if not key:
                    raise _HttpError(404, "no such thread")
                self._json(200, store.thread(segs[1], key))
                return None
            if n == 2 and segs[0] == "files":
                self._file(segs[1])
                return None
            if segs == ["events"]:
                self._events(query)
                return None
            if segs == ["needs"]:
                # What the owner put aside with Not done waits outside Needs
                # you (thread_state.put_aside); the engine still reads it.
                self._json(200, {"threads": fe.named([r for r in store.needs(NEEDS_CAP, waits_on_you=True)
                                                      if not r.get("aside")])})
                return None
            if segs == ["requests"]:
                self._json(200, fe.requests(self._int(query, "limit", REQUESTS_LIMIT, 1, REQUESTS_CAP)))
                return None
            if segs == ["recent"]:
                out = store.recent(self._int(query, "limit", RECENT_LIMIT, 1, RECENT_CAP))
                hidden = fe.diagnostic_channels()  # the health room's stay out in any mode
                out["threads"] = [t for t in out["threads"] if t["channel"] not in hidden]
                fe.named(out["threads"])
                self._json(200, out)
                return None
            if segs == ["search"]:
                q = (query.get("q") or [""])[0].strip()
                if not q:
                    raise _HttpError(400, "q is required")
                if len(q) > MAX_SEARCH_CHARS:
                    raise _HttpError(400, "the search is too long")
                ch = store.canonical((query.get("channel") or [""])[0]) or None
                if ch:
                    self._need_channel(ch)
                limit = self._int(query, "limit", 50, 1, SEARCH_CAP)
                self._json(200, {"results": fe.named(store.search(q, ch, limit), "thread_title"),
                                 "mode": store.search_mode})
                return None
            if segs == ["find"]:
                q = (query.get("q") or [""])[0].strip()
                if not q:
                    raise _HttpError(400, "q is required")
                if len(q) > MAX_SEARCH_CHARS:
                    raise _HttpError(400, "the search is too long")
                self._json(200, fe.find(q, self._int(query, "limit", FIND_LIMIT, 1, FIND_CAP),
                                        (query.get("tz") or [""])[0][:64]))
                return None
        if n == 3 and segs[0] == "messages" and method in ("PATCH", "DELETE"):
            # The owner's own message: a chat action, as a message is.
            if method == "DELETE":
                self._json(200, fe.web_remove(segs[1], segs[2]))
                return None
            text = self._read_json().get("text")
            if not isinstance(text, str) or not text.strip():
                raise _HttpError(400, "text is required")
            if len(text) > MAX_TEXT_CHARS:
                raise _HttpError(400, "text is too long")
            self._refuse_pair_link(text)
            self._json(200, fe.web_edit(segs[1], segs[2], text))
            return None
        if segs and segs[0] == "relay":
            if method != "GET":
                # A device added here would outlast this browser's removal.
                self._refuse_code_paired("add, approve or remove a device")
            self._relay_api(method, segs[1:])
            return None
        if segs and segs[0] == "status":
            self._status(method, segs[1:], relayed)
            return None
        if segs and segs[0] == "home":
            return self._home(method, segs[1:], query)
        if n == 2 and segs[0] == "settings":
            self._settings(method, segs[1])
            return None
        if method == "PATCH" and n == 2 and segs[0] == "channels":
            # The owner renames a room or gives it a color: a chat action, like a message.
            body = self._read_json()
            if isinstance(body, dict) and set(body) == {"color"}:
                self._json(200, fe.web_color(segs[1], body["color"]))
                return None
            if isinstance(body, dict) and set(body) == {"pinned"}:
                self._json(200, fe.web_pin(segs[1], body["pinned"]))
                return None
            row, after = fe.web_rename(segs[1], body.get("name"))
            self._json(200, row)
            return after
        if method == "POST":
            if n == 3 and segs[0] == "channels" and segs[2] in ("archive", "unarchive"):
                self._json(200, fe.web_archive(segs[1], segs[2] == "archive"))
                return None
            if n == 3 and segs[0] == "channels" and segs[2] in ("mute", "unmute"):
                self._json(200, fe.web_mute(segs[1], segs[2] == "mute"))
                return None
            if n == 3 and segs[0] == "channels" and segs[2] == "messages":
                body = self._read_json()
                text = body.get("text")
                if not isinstance(text, str) or not text.strip():
                    raise _HttpError(400, "text is required")
                if len(text) > MAX_TEXT_CHARS:
                    raise _HttpError(400, "text is too long")
                self._refuse_pair_link(text)
                nonce = body.get("nonce")
                if nonce is not None and (not isinstance(nonce, str) or len(nonce) > NONCE_MAX_CHARS):
                    raise _HttpError(400, "nonce is a short string")
                # The app marks a canned text a tap sends (`tap`): the mark
                # only takes the typed-words proof away, never gives it.
                key = self._key(body.get("thread_key"))
                row, after = fe.web_message(segs[1], text, key, nonce, tap=body.get("tap") is True)
                hint = None if key else fe.room_hint(segs[1], text)
                self._json(200, {**row, "suggest": hint} if hint else row)
                return after
            if n == 3 and segs[0] == "channels" and segs[2] == "files":
                return self._upload(segs[1])
            if segs == ["intake"]:
                # A drop with no conversation chosen: a new conversation in
                # the EA channel, filed by the core (web_intake). A chat
                # action, like an upload.
                return self._upload(None)
            if n == 3 and segs[0] == "channels" and segs[2] == "read":
                # Mark all as read: every message of the channel is read
                # (WebStore.mark_read), and the `read` event carries the
                # cleared counts to every open app. A chat action.
                self._need_channel(segs[1])
                self._json(200, store.mark_read(segs[1]))
                return None
            if n == 5 and segs[0] == "channels" and segs[2] == "threads" and segs[4] == "read":
                # The owner looks at a thread on some device: its read mark
                # moves (never back, never past `upto`, the newest message the
                # app showed), and the `read` event carries the channel's
                # counts to every open app (WebStore.mark_thread_read). A
                # chat action, like a message.
                self._need_channel(segs[1])
                key = store.thread_of(segs[1], segs[3])
                if not key:
                    raise _HttpError(404, "no such thread")
                upto = self._read_json().get("upto")
                if upto is not None and (isinstance(upto, bool) or not isinstance(upto, int)
                                         or upto < 0):
                    raise _HttpError(400, "upto is the seq of a message")
                self._json(200, store.mark_thread_read(segs[1], key, upto))
                if fe.thread_opened is not None:
                    try:
                        fe.thread_opened(segs[1], key)
                    except Exception as e:
                        log.warning("web chat: the host's note of an opened thread failed: %s", e)
                return None
            if n == 4 and segs[0] == "messages" and segs[3] == "react":
                emoji = self._read_json().get("emoji")
                if not isinstance(emoji, str):
                    raise _HttpError(400, "emoji is required")
                self._json(200, fe.web_react(segs[1], segs[2], emoji))
                return None
            if n == 4 and segs[0] == "messages" and segs[3] == "cancel-turn":
                run_id = self._read_json().get("run_id")
                if not isinstance(run_id, str) or not run_id or len(run_id) > 80:
                    raise _HttpError(400, "run_id is required")
                self._json(200, fe.web_cancel_turn(segs[1], segs[2], run_id))
                return None
            if n == 4 and segs[0] == "threads" and segs[3] == "state":
                # The owner's override is a chat action, like a message: a
                # device the relay lets chat may mark a thread waiting. Done
                # and Not done can answer a close card or reach the host's
                # records (_ts.WRITES_BACK), so they take the card buttons'
                # lock.
                state = self._read_json().get("state")
                if not isinstance(state, str):
                    raise _HttpError(400, "state is done, needs_you or waiting")
                if state in _ts.WRITES_BACK:
                    self._refuse_relay_deny("act on a card")
                row = fe.web_set_state(segs[1], segs[2], state)
                if state == "done":
                    # Done reads the thread too, so the Chat badge counts
                    # only open conversations.
                    key = store.thread_of(segs[1], segs[2])
                    if key:
                        store.mark_thread_read(segs[1], key)
                self._json(200, row)
                return None
            if segs == ["diag"]:
                # What a browser saw while it could not connect (app.js diagNote):
                # logged, so a phone's failure off the owner's network can be
                # read in the bot's log. Bounded, owner-only, never stored.
                entries = self._read_json().get("entries")
                if not isinstance(entries, list):
                    raise _HttpError(400, "entries is required")
                for entry in entries[:20]:
                    log.info("web chat diag: %s", json.dumps(entry, sort_keys=True)[:2000])
                self._json(200, {"ok": True, "logged": min(len(entries), 20)})
                return None
            if segs == ["push", "subscribe"]:
                self._push_subscribe(self._read_json())
                self._json(200, {"ok": True})
                return None
            if segs == ["push", "seen"]:
                # The app shows a thread and closed its notifications in this
                # browser: the bot owes it (its `endpoint`, when it has push
                # on) no clear for the thread, and unless `elsewhere` is
                # false clears the thread on every other browser
                # (WebFrontend.web_seen).
                body = self._read_json()
                endpoint, tag = body.get("endpoint", ""), body.get("tag")
                elsewhere = body.get("elsewhere", True)
                if not (isinstance(tag, str) and tag):
                    raise _HttpError(400, "tag is required")
                if not isinstance(endpoint, str) or not isinstance(elsewhere, bool):
                    raise _HttpError(400, "endpoint is a string and elsewhere true or false")
                self._pusher()
                self._json(200, {"ok": True, "owed": fe.web_seen(tag[:200], endpoint, elsewhere)})
                return None
            if segs == ["push", "unclosed"]:
                # The app's sweep as it opens: the tags whose notifications no
                # clear reached in this browser (Apple's push service takes
                # none), which the page closes; the bot drops what it answers.
                endpoint = self._read_json().get("endpoint")
                if not isinstance(endpoint, str) or not endpoint:
                    raise _HttpError(400, "endpoint is required")
                self._json(200, {"ok": True,
                                 "tags": self._pusher().store.push_unclosed_take(endpoint)})
                return None
            if segs == ["push", "unsubscribe"]:
                endpoint = self._read_json().get("endpoint")
                if not isinstance(endpoint, str) or not endpoint:
                    raise _HttpError(400, "endpoint is required")
                self._json(200, {"ok": True,
                                 "removed": self._pusher().store.push_unsubscribe(endpoint)})
                return None
            if segs == ["push", "revoke"]:
                self._refuse_relay_deny("revoke a subscription")
                sub_id = self._read_json().get("id")
                if not isinstance(sub_id, str) or not sub_id:
                    raise _HttpError(400, "id is required")
                self._json(200, {"ok": True,
                                 "removed": self._pusher().store.push_revoke(sub_id)})
                return None
            if n == 4 and segs[0] == "cards" and segs[3] == "actions":
                # The Send and Create buttons: never from a device paired on
                # the relay's origin below "all", whatever its relay allows.
                self._refuse_relay_deny("act on a card")
                body = self._read_json()
                action_id = body.get("action_id")
                if not isinstance(action_id, str) or not action_id:
                    raise _HttpError(400, "action_id is required")
                selected, text = body.get("selected"), body.get("text")
                self._refuse_pair_link(text)
                trigger = fe.new_modal_trigger()
                grant: dict = {}
                after = fe.web_action(segs[1], segs[2], action_id,
                                      selected if isinstance(selected, str) else "",
                                      text if isinstance(text, str) else "", trigger,
                                      proof=body.get("proof"), grant=grant)
                if after is None:
                    fe.modal_done(trigger)
                else:
                    after = functools.partial(fe.run_then_done, after, trigger)
                self._json(200, {"ok": True, "trigger": trigger, **grant})
                return after
            if n == 2 and segs[0] == "modals":
                # Saving a window a card button opened (a draft's text): the
                # same lock as the card's buttons.
                self._refuse_relay_deny("act on a card")
                after = fe.modal_submit(segs[1], self._read_json().get("values"))
                self._json(200, {"ok": True})
                return after
        raise _HttpError(404, "not found")

    def _status(self, method: str, rest: list[str], relayed: bool) -> None:
        """`/api/status`: the status light (docs/webchat.md, Status light).
        GET answers the summary to any device that reads, with `details`,
        whether this one may open a condition's details. The details
        (`/api/status/<id>`: the technical detail and log lines) and marking
        a notice read (`POST /api/status/<id>/read`) answer only in the
        owner's own web chat, as a settings change does: a relayed request
        gets 403 with the words the sheet shows. An id is a condition's or
        a history entry's key. `POST /api/status/seen` says the owner opened
        the sheet (the history's quiet mark goes), from any device."""
        light = self.fe.light
        if light is None:
            raise _HttpError(404, "no status light")
        if method == "GET" and not rest:
            self._json(200, {**light.summary(), "details": not relayed})
            return
        if method == "POST" and rest == ["seen"]:
            seen = getattr(light, "mark_seen", None)
            self._json(200, {**(seen() if callable(seen) else light.summary()), "details": not relayed})
            return
        if len(rest) == 1 and method == "GET" or len(rest) == 2 and method == "POST" and rest[1] == "read":
            if relayed:
                raise _HttpError(403, LIGHT_DETAILS_REFUSED)
            cid = rest[0]
            if not cid or len(cid) > 120:
                raise _HttpError(404, "no such condition")
            out = light.details(cid) if method == "GET" else light.mark_read(cid)
            if out is None:
                raise _HttpError(404, "no such condition")
            self._json(200, out)
            return
        raise _HttpError(404, "not found")

    def _home(self, method: str, rest: list[str], query: dict) -> Callable[[], None] | None:
        """`/api/home`: Today as the app draws it (docs/webchat.md, Today),
        for the device's time zone (`tz`, an IANA name; another is ignored).
        Read like Action requests, by any device that reads. An older copy
        of the app's `checkin` and `full` change nothing.

        An item opened in place (docs/webchat.md, Home items): `GET
        /api/home/item?ref=` is read like Home, by any device that reads;
        `POST /api/home/deeper` starts its deeper briefing, a read too. `POST
        /api/home/act` (a choice) and `POST /api/home/undo` follow the rule
        of Action requests' buttons: never from a device paired on the
        relay's origin below "all". A choice sends no mail and creates no
        event; it carries no confirmation token.

        `POST /api/home/here` is the sky's "Where am I?" on a trip
        (docs/webchat.md, The sky): the device's latitude, longitude and time
        zone, which the owner's own Tacitus keeps for this trip. A chat
        action like a reaction, so a phone away from home can send it. With
        {"auto": true, "dev"} it is Follow where I am: the place Home asked
        for (its sky's `want`), rounded on the device, from a device that
        may report (_may_follow); `GET /api/home` with `dev` keeps that
        device's time zone.

        The commute (docs/webchat.md, The commute): Home's `commute` is its
        card, as `GET /api/home/commute` answers it; a request that may not
        open its file (_file) gets neither. `POST /api/home/commute` with
        {"act": "prepare" | "start" | "not_today", "batch": n} prepares
        today's batch n as its text in the web store for Copy for Claude
        when none was ready (the answer carries the text's id, name,
        type and size), marks it started, or hides the card for the day;
        under the rule of a choice."""
        home = self.fe.home
        if home is None:
            raise _HttpError(404, "no Home")
        if method == "GET" and not rest:
            tz = (query.get("tz") or [""])[0][:64]
            device = (query.get("dev") or [""])[0][:40]
            follows = bool(device) and callable(getattr(home, "follow_zone", None)) and self._may_follow()
            if follows:
                home.follow_zone(device, tz)
            got = home.payload(tz)
            if got.get("commute") and not self._relay_cards_allowed():
                got = {**got, "commute": None}  # its file opens only where a choice may be made (_file)
            if follows and got.get("sky"):
                got = {**got, "sky": {**got["sky"], "want": home.wants_place(device, tz)}}
            self._json(200, got)
            return None
        if method == "GET" and rest == ["item"]:
            ref = (query.get("ref") or [""])[0]
            if not ref or len(ref) > HOME_REF_MAX:
                raise _HttpError(400, "ref names an item on Home")
            got = home.item(ref, (query.get("tz") or [""])[0][:64])
            if got is None:
                self._json(404, {"ok": False, "said": "This is not on your list any more."})
                return None
            self._json(200, got)
            return None
        if method == "POST" and rest == ["act"]:
            self._refuse_relay_deny("act on a card")
            body = self._read_json()
            ref, choice = body.get("ref"), body.get("choice")
            arg, seen = body.get("arg", ""), body.get("version", "")
            if not isinstance(ref, str) or not ref or len(ref) > HOME_REF_MAX:
                raise _HttpError(400, "ref names an item on Home")
            if not isinstance(choice, str) or not choice or len(choice) > 120:
                raise _HttpError(400, "choice is one of the item's choices")
            if not isinstance(arg, str) or len(arg) > MAX_TEXT_CHARS:
                raise _HttpError(400, "arg is a short text")
            self._refuse_pair_link(arg)
            if not isinstance(seen, str) or len(seen) > 64:
                raise _HttpError(400, "version is the item's version")
            try:
                out, after = home.act(ref, choice, arg, seen)
            except Exception:
                log.exception("web chat: a choice on a Home item failed")
                out, after = {"ok": False, "said": HOME_ACT_FAILED}, None
            self._json(200, out)
            return after
        if method == "POST" and rest == ["undo"]:
            self._refuse_relay_deny("act on a card")
            token = self._read_json().get("token")
            if not isinstance(token, str) or not token or len(token) > 64:
                raise _HttpError(400, "token is the one the choice gave")
            try:
                out = home.undo(token)
            except Exception:
                log.exception("web chat: an undo on Home failed")
                out = {"ok": False, "said": HOME_ACT_FAILED}
            self._json(200, out)
            return None
        if method == "POST" and rest == ["deeper"]:
            ref = self._read_json().get("ref")
            if not isinstance(ref, str) or not ref or len(ref) > HOME_REF_MAX:
                raise _HttpError(400, "ref names an item on Home")
            got = home.deeper(ref)
            if got is None:
                self._json(404, {"ok": False, "said": "This is not on your list any more."})
                return None
            self._json(200, got)
            return None
        if method == "POST" and rest == ["here"] and getattr(home, "here", None) is not None:
            body = self._read_json()
            lat, lon, tz = body.get("lat"), body.get("lon"), body.get("tz", "")
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lon)) \
                    or not isinstance(tz, str) or len(tz) > 64:
                raise _HttpError(400, "lat and lon are numbers, tz the name of a time zone")
            auto = body.get("auto") is True and callable(getattr(home, "follow_here", None))
            if auto and not self._may_follow():
                raise _HttpError(403, "the sky does not follow this device's place")
            device = body.get("dev", "")
            if auto and (not isinstance(device, str) or len(device) > 40):
                raise _HttpError(400, "dev is this device's key")
            try:
                self._json(200, home.follow_here(device, lat, lon, tz) if auto else home.here(lat, lon, tz))
            except ValueError as e:
                raise _HttpError(400, str(e)[:300]) from None
            return None
        if rest == ["commute"] and callable(getattr(home, "commute", None)):
            if method == "GET":
                off = {"show": False, "lines": []}
                self._json(200, home.commute_card() if self._relay_cards_allowed() else off)
                return None
            if method == "POST":
                self._refuse_relay_deny("act on a card")
                body = self._read_json()
                act, n = body.get("act"), body.get("batch", 0)
                if act not in ("prepare", "start", "not_today"):
                    raise _HttpError(400, "act is prepare, start or not_today")
                if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= 9:
                    raise _HttpError(400, "batch is the number of today's choice")
                try:
                    out = home.commute(act, n)
                except Exception:
                    log.exception("web chat: the commute's act failed")
                    out = {"ok": False, "said": HOME_ACT_FAILED}
                self._json(200, out)
                return None
        raise _HttpError(404, "not found")

    def _settings(self, method: str, name: str) -> None:
        """`/api/settings/<name>`: a settings page the host registered.
        GET answers its data; POST saves the JSON body, which only the
        owner's own web chat may do (never a relayed request). A page
        with `acts` holds what a card's button started, so it answers and
        takes a body only from a request that may press a card, as the
        button itself does."""
        page = self.fe.settings_pages.get(name)
        if page is None:
            raise _HttpError(404, "no such settings page")
        acts = getattr(page, "acts", False)
        if acts and not self._relay_cards_allowed():
            raise _HttpError(403, "this device does not press card buttons")
        if method == "GET":
            try:
                out = page.get()
            except ValueError as e:   # a page that cannot be read says why
                raise _HttpError(400, str(e)[:500]) from None
            self._json(200, out)
            return
        if not acts:
            if self.headers.get("X-Tacitus-Relay") is not None:
                raise _HttpError(403, "settings change only in the owner's own web chat")
            self._refuse_code_paired("change a setting")
        body = self._read_json()
        # Who made the change, for a page that logs it: the credential that
        # signed this request in, and the device a relayed request names.
        who = {"credential": getattr(self, "_credential", "") or "unknown"}
        device = (self.headers.get("X-Tacitus-Relay") or "").strip()
        if device:
            who["device"] = device
        try:
            if "who" in inspect.signature(page.save).parameters:
                out = page.save(body, who=who)
            else:
                out = page.save(body)
        except ValueError as e:
            raise _HttpError(400, str(e)[:500]) from None
        self._json(200, out)

    # the relay's owner routes (docs/webchat-relay.md, For the web front end)

    def _may_follow(self) -> bool:
        """A device whose place Home's sky may follow (docs/webchat.md, The
        sky): the owner's own web chat, or a phone paired on the bot's own
        origin and approved, at "all"; never a device paired on the relay's
        origin below "all", nor a computer handed the hosted copy."""
        rec = self._relayed_device()
        if rec is None:
            return True
        return rec.get("origin") == "own" and not rec.get("pending") and self._relay_cards_allowed()

    def _relay_cards_allowed(self) -> bool:
        """False for a request the relay client marks as one that may not
        confirm a card: `X-Tacitus-Relay-Cards: deny`, or a relayed request
        (`X-Tacitus-Relay`) without `allow`. The app reads it in /api/me."""
        cards = (self.headers.get("X-Tacitus-Relay-Cards") or "").strip().lower()
        if self.headers.get("X-Tacitus-Relay") is None and not cards:
            return True
        return cards == "allow"

    def _relayed_owner_route(self, method: str, segs: list[str]) -> bool:
        """True for a relayed request to one of RELAYED_OWNER_ROUTES that
        the relay client marked as allowed: its X-Tacitus-Relay-Device is
        the device the request came through (X-Tacitus-Relay), and that
        device is paired on the bot's own origin and approved. Anything
        else relayed stays out of the owner routes."""
        if (method, tuple(segs)) not in RELAYED_OWNER_ROUTES:
            return False
        return bool(self._relay_owner_device())

    def _relay_owner_device(self) -> str:
        """The device a relayed owner request comes from, once it checks
        (`_relayed_owner_route`); "" for any other request."""
        relay = self.fe.relay
        mark = (self.headers.get(OWNER_DEVICE_HEADER) or "").strip()
        device = (self.headers.get("X-Tacitus-Relay") or "").strip()
        if relay is None or not _DEVICE_RE.match(mark) or mark != device:
            return ""
        rec = relay.store.device_by_id(device)
        if rec is None or rec.get("origin") != "own" or rec.get("pending"):
            return ""
        return device

    def _relayed_device(self) -> dict | None:
        """The device record of a relayed request (X-Tacitus-Relay); None
        for a request that did not come through the relay, {} for a device
        that is not paired."""
        device = (self.headers.get("X-Tacitus-Relay") or "").strip()
        if self.headers.get("X-Tacitus-Relay") is None and self.headers.get(OWNER_DEVICE_HEADER) is None:
            return None
        relay = self.fe.relay
        if relay is None or not _DEVICE_RE.match(device):
            return {}
        return relay.store.device_by_id(device) or {}

    def _owner_routes(self) -> dict:
        """What /api/me says of the device management this request reaches:
        `owner_routes` "all" in the owner's own web chat, "handoff" through
        the relay from an approved phone paired on the bot's own origin
        (RELAYED_OWNER_ROUTES), "none" from any other device; `handoff`,
        whether "A computer" works from here now; `pair_codes`, whether
        Settings may offer Pair a browser (one-time codes, made in the
        owner's own web chat only); `code_paired`, whether this browser
        signed in with a one-time code: such a browser manages no device,
        makes no code and saves no setting (_refuse_code_paired), and may
        remove only itself."""
        rec = self._relayed_device()
        paired = bool(getattr(self, "_pair_device", ""))
        if paired:
            routes = "none"
        elif rec is None:
            routes = "all"
        elif rec.get("origin") == "own" and not rec.get("pending"):
            routes = "handoff"
        else:
            routes = "none"
        return {"owner_routes": routes, "pair_codes": routes == "all", "code_paired": paired,
                "handoff": routes != "none" and self._handoff_refusal(self.fe.relay) == ""}

    def _handoff_refusal(self, relay: Any) -> str:
        """Why a handoff to a computer would not work now, in plain words;
        "" when it would."""
        from .relay_client import bundle_hash_of
        if relay is None:
            return (f"{_names.product()} is not set up to reach devices outside your own network, so it "
                    "cannot add a computer that way.")
        if not getattr(relay, "hosted_app", ""):
            return f"Adding a computer with a code is turned off for this {_names.product()}."
        if not bundle_hash_of(self.fe):
            return (f"This {_names.product()} cannot sign its app, so a computer could not check the copy "
                    "it opens.")
        return ""

    def _relay_api(self, method: str, rest: list[str]) -> None:
        """`/api/relay/...`: the owner pairs a phone, makes a handoff code
        for a computer, lists, approves (and chooses whether a relay-origin
        or hosted device may press card buttons) and revokes the paired
        devices and reads the client's state. `_api` has refused a relayed
        request already, except a phone's attestation and the relayed owner
        routes, so the others answer only in the owner's own web chat (the
        tailnet, or this machine). A relayed owner request (`by`, its
        device) lists, starts a handoff, and approves or removes only a
        computer that a handoff it started set up. A
        pairing opens the app on the bot's own origin, or with `{"via":
        "relay"}` on the relay's copy, which checks its code against the
        hash of the signed app bundle the link carries."""
        relay = self.fe.relay
        by = self._relay_owner_device()
        if method == "GET" and rest == ["status"]:
            self._json(200, {"enabled": relay is not None, **(relay.status() if relay else {}),
                             **(self._pair_ways(relay) if relay
                                else {"handoff": False, "hosted_app": ""})})
            return
        if method == "POST" and rest == ["handoff"]:
            self._relay_handoff(relay, by)
            return
        if relay is None:
            raise _HttpError(404, "the relay is off")
        if method == "POST" and rest == ["approve"]:
            body = self._read_json()
            device, cards = body.get("device"), body.get("cards", False)
            if not isinstance(device, str) or not _DEVICE_RE.match(device):
                raise _HttpError(400, "device is a 16-character device id")
            if not isinstance(cards, bool):
                raise _HttpError(400, "cards is true or false")
            rec = relay.store.device_by_id(device)
            if rec is None:
                raise _HttpError(404, "no such device")
            if by and not (rec.get("handoff") is True and rec.get("by") == by):
                raise _HttpError(403, "From this phone you can approve only a computer it "
                                      "added with a code.")
            if not relay.approve(device, cards=cards):
                raise _HttpError(404, "no such device")
            if by:
                self._relay_handoff_notice(by, rec, approved=True)
            self._json(200, {"ok": True})
            return
        if method == "POST" and rest == ["attest"]:
            self._attest(relay)
            return
        if method == "GET" and rest == ["devices"]:
            rows = relay.devices()
            if by:
                for row in rows:
                    if row.get("id") == by:
                        row["this_device"] = True
            self._json(200, rows)
            return
        if method == "POST" and rest == ["pair"]:
            self._relay_pair(relay)
            return
        if method == "POST" and rest == ["revoke"]:
            device = self._read_json().get("device")
            if not isinstance(device, str) or not _DEVICE_RE.match(device):
                raise _HttpError(400, "device is a 16-character device id")
            if by:
                rec = relay.store.device_by_id(device)
                if rec is None:
                    raise _HttpError(404, "no such device")
                if not (rec.get("handoff") is True and rec.get("by") == by):
                    raise _HttpError(403, "From this phone you can remove only a computer it "
                                          f"added with a code. Remove other devices in {_names.product()} "
                                          "on your own network.")
            if not relay.revoke(device):
                raise _HttpError(404, "no such device")
            if web_push.AVAILABLE:
                self.fe.push.prune()  # the removed device's push subscriptions go now
            self._json(200, {"ok": True})
            return
        raise _HttpError(404, "not found")

    def _relay_handoff(self, relay: Any, by: str) -> None:
        """`POST /api/relay/handoff`, `{}`: a one-time code that sets up a
        computer at the hosted copy of the app (relay_client.make_handoff).
        `open` is the address to type there; `access` what the computer
        may do once approved; `pairing` the id the computer's device row
        carries once it takes the code. 409 with a plain reason when the
        handoff cannot work here, 429 past a phone's limit of codes, 503
        when the relay did not take it. Through the relay (`by`) the owner
        hears of it in the DM."""
        from .relay_client import (BUNDLE_ACCESS, HandoffLimit, HandoffUnavailable, RelayError,
                                   bundle_hash_of)
        sized = self.headers.get("Content-Length") not in (None, "0") \
            or self.headers.get("Transfer-Encoding")
        if sized:
            self._read_json(MAX_PAIR_BYTES)
        why = self._handoff_refusal(relay)
        if why:
            raise _HttpError(409, why)
        try:
            out = relay.new_handoff(bundle_hash_of(self.fe), by=by or "owner")
        except HandoffLimit as e:
            raise _HttpError(429, str(e)) from None
        except HandoffUnavailable as e:
            log.warning("web chat: the relay did not take a handoff: %s", e)
            raise _HttpError(503, f"{_names.product()} could not pass the code on just now. Try again in "
                                  "a minute.") from None
        except RelayError as e:
            log.warning("web chat: no handoff: %s", e)
            raise _HttpError(409, f"{_names.product()} could not make a code for a computer now.") from None
        except Exception:
            log.exception("web chat: the handoff failed")
            raise _HttpError(503, f"{_names.product()} could not pass the code on just now. Try again in "
                                  "a minute.") from None
        if by:
            self._relay_handoff_notice(by)
        self._json(200, {"code": out["code"], "expires": out["expires"], "pairing": out["pairing"],
                         "open": relay.handoff_address(), "access": BUNDLE_ACCESS})

    def _relay_handoff_notice(self, by: str, new: dict | None = None,
                              approved: bool = False) -> None:
        """The owner's DM notice of a handoff started, or a computer
        approved, from a phone through the relay: which phone, and the
        computer's name and six-digit code. Never the handoff code."""
        relay = self.fe.relay
        rec = (relay.store.device_by_id(by) if relay is not None else None) or {}
        phone = f"\"{rec.get('name') or 'device'}\" ({by})"
        if approved and new is not None:
            code = str(new.get("code") or "")
            shown = f", code {code[:3]} {code[3:]}" if code else ""
            text = (f"Your phone {phone} approved the computer \"{new.get('name')}\" "
                    f"({new.get('id')}){shown}. If that was not you, remove both under Add a "
                    "device.")
        else:
            text = (f"Your phone {phone} made a code to add a computer. It works once, for ten "
                    "minutes. If that was not you, remove that phone under Add a device.")
        try:
            self.fe._relay_notice(text)
        except Exception:
            log.exception("web chat: the handoff notice failed")

    def _pair_ways(self, relay: Any) -> dict:
        """How "Add a device" can pair: `pair_own`, a link to the bot's own
        origin (public_url); `pair_relay`, a link to the relay's copy of
        the app with the signed bundle's hash (`bundle`); `relay_app`, that
        the relay serves a copy at all (a relay installed without the app
        answers "not found" there, so the dialog hides that way); `handoff`,
        that a code for a computer would work now, and `hosted_app`, where
        that computer opens the app ("" when the handoff is off)."""
        from .relay_client import bundle_hash_of
        bundle = bundle_hash_of(self.fe)
        return {"pair_own": relay.can_pair_own(), "pair_relay": bool(bundle),
                "relay_app": relay_serves_app(getattr(relay, "relay_url", "")),
                "bundle": bundle or None, "handoff": self._handoff_refusal(relay) == "",
                "hosted_app": getattr(relay, "hosted_app", "")}

    def _relay_pair(self, relay: Any) -> None:
        """`POST /api/relay/pair`, `{}` or `{"via": "own" | "relay"}`: a
        one-time pairing link. Through the relay the link opens the
        relay's copy of the app and carries the bundle hash; once approved,
        that device reads and chats (`access`), and presses card buttons
        only when the owner allows them for it."""
        from .relay_client import BUNDLE_ACCESS, RelayError, bundle_hash_of, relay_app_url
        from .relay_crypto import PairingPayload
        sized = self.headers.get("Content-Length") not in (None, "0") \
            or self.headers.get("Transfer-Encoding")
        via = (self._read_json(MAX_PAIR_BYTES) if sized else {}).get("via", "own")
        if via not in ("own", "relay"):
            raise _HttpError(400, 'via is "own" or "relay"')
        bundle = bundle_hash_of(self.fe)
        if via == "relay" and not bundle:
            raise _HttpError(409, "pairing through the relay needs the signed app bundle, "
                                  "which this build does not have")
        if via == "relay" and not relay_serves_app(getattr(relay, "relay_url", "")):
            raise _HttpError(409, "the relay serves no copy of the app, so a phone cannot "
                                  "start there; set the phone up on the tailnet instead")
        try:
            if via == "relay":
                link = relay.new_pairing(app_url=relay_app_url(relay.relay_url),
                                         relay_origin=True, bundle=bundle)
            else:
                link = relay.new_pairing(bundle=bundle)
            expires = PairingPayload.from_string(link).expires
        except RelayError as e:
            raise _HttpError(409, str(e)) from None
        except Exception:
            log.exception("web chat: the relay could not open a pairing")
            raise _HttpError(503, "the relay could not open a pairing") from None
        # The link is the QR code's text; the app draws the code itself.
        self._json(200, {"link": link, "qr": link, "expires": expires, "origin": via,
                         "bundle": bundle or None,
                         "access": BUNDLE_ACCESS if via == "relay" else "all"})

    def _attest(self, relay: Any) -> None:
        """A phone's check of its app (docs/webchat.md, Code integrity): it
        posts, through the relay, the bundle hash it verified. The device's
        record says `bundle_verified`, with the hash and the bot's release,
        when that is the hash the bot signs now; any other hash clears it.
        The record grants nothing: the code that checked came from the
        relay, so only the owner lets a device press card buttons."""
        device = (self.headers.get("X-Tacitus-Relay") or "").strip()
        if not _DEVICE_RE.match(device):
            raise _HttpError(400, "a phone attests its app through the relay")
        bundle = self._read_json().get("bundle")
        if not isinstance(bundle, str) or not _BUNDLE_HASH_RE.match(bundle):
            raise _HttpError(400, "bundle is a sha256 in hex")
        current = self.fe.bundle_hash()
        ok = bool(current) and hmac.compare_digest(bundle, current)
        release = web_bundle.release()
        if not relay.attest(device, bundle if ok else "", release):
            raise _HttpError(404, "no such device")
        if not ok:
            self._json(409, {"error": "not the bundle the bot signs now",
                             "bundle_verified": False})
            return
        self._json(200, {"ok": True, "bundle_verified": True, "release": release})

    def _manifest(self) -> None:
        """The signed manifest of the app's files: public data, never
        cached (docs/webchat.md, Code integrity)."""
        bundle = self.fe.bundle
        if bundle is None:
            raise _HttpError(404, "the app is not signed")
        self._send(200, bundle.body, "application/json; charset=utf-8",
                   (("Cache-Control", "no-store"),))

    # checks and inputs

    def _is_owner(self) -> bool:
        """The owner: the Tailscale login header on a connection that
        tailscaled itself opened (it sets the header and strips one a
        client sent; any other local process could forge it), still up
        after the lookup, for a request from another device of the
        tailnet (tailnet_source); or the pairing cookie. A header refused
        after the peer check leaves the cookie as the way in, and the 401
        says why."""
        fe = self.fe
        self._credential = ""
        self._pair_device = ""
        self._denied_hint = ""
        verdict = login_refusal(
            self.connection, self.client_address, self.headers,
            fe.tailscale_login if fe.trust_tailscale_header else "",
            peer_check=fe.peer_is_tailscaled, header_refusal=fe.header_refusal)
        if verdict is not None:
            ok, why = verdict
            if ok:
                self._credential = "header"
                return True
            self._denied_hint = why
            if why and why not in (HEADER_OFF_HINT, MAC_HINT) and why not in _HEADER_REFUSALS_LOGGED:
                _HEADER_REFUSALS_LOGGED.add(why)
                log.warning("web chat: the Tailscale login header did not count: %s", why)
        token = fe.pair_token()
        if token:
            cookie = self._cookie(COOKIE)
            if cookie and hmac.compare_digest(cookie.encode("utf-8"), token.encode("utf-8")):
                self._credential = "cookie"
                return True
            # A browser paired with a one-time code: its own cookie, checked
            # against the store on every request, so Remove ends it at once.
            m = DEVICE_COOKIE_RE.fullmatch(cookie)
            if m and fe.store.pair_device(m[1], m[2], fe.pair_hash()) is not None:
                self._credential, self._pair_device = "device", m[1]
                return True
        return False

    def _cookie(self, name: str) -> str:
        raw = self.headers.get("Cookie") or ""
        try:
            jar = http.cookies.SimpleCookie()
            jar.load(raw)
        except http.cookies.CookieError:
            return ""
        morsel = jar.get(name)
        return morsel.value if morsel is not None else ""

    def _navigation(self) -> bool:
        """A browser's own load of a page (typed, a link, the installed app
        opening), never a script's fetch: Sec-Fetch-Mode navigate."""
        return (self.headers.get("Sec-Fetch-Mode") or "").strip().lower() == "navigate"

    def _host(self) -> str:
        """The host this request names (effective_host): `Host`, or on the
        Tailscale daemon's own connection to the Unix socket the one
        `X-Forwarded-Host` it sets."""
        return effective_host(self.connection, self.client_address, self.headers)

    def _check_host(self) -> None:
        """An API request names this server: public_url's host and port, or
        a loopback name with this server's port. Anything else (a page on a
        name rebound to this host) is misdirected."""
        host = self._host()
        if not self.fe.host_allowed(host):
            self._log_host_refusal()
            raise _HttpError(421, "this server does not answer for that host")

    def _log_host_refusal(self) -> None:
        """One log line per kind for a host refused on the Unix socket,
        where a refusal can mean the direct address is broken for every
        browser: the daemon's own connection named a host this chat does
        not answer for, or the request carries X-Forwarded-Host (as
        tailscale serve's do) on a connection the peer check did not take
        for the daemon's, so `Host` was read."""
        if self.client_address != UNIX_PEER:
            return
        if daemon_on_socket(self.connection, self.client_address):
            if "daemon" not in _HOST_REFUSAL_LOGGED:
                _HOST_REFUSAL_LOGGED.add("daemon")
                log.warning("web chat: tailscale serve asked for a host this chat does not "
                            "answer for (X-Forwarded-Host is absent, or is not public_url's "
                            "host and port); browsers on the direct address get 421")
        elif "peer" not in _HOST_REFUSAL_LOGGED and self.headers.get_all("X-Forwarded-Host"):
            _HOST_REFUSAL_LOGGED.add("peer")
            log.warning("web chat: a request on the Unix socket carries X-Forwarded-Host, but "
                        "its connection did not pass as the Tailscale daemon's (%s), so `Host` "
                        "was read and the request got 421; if this was tailscale serve, "
                        "browsers on the direct address get 421",
                        socket_peer_note(self.connection))

    def _check_fetch_site(self) -> None:
        """A request a page of another origin made (a deck on another port
        of this host is same-site) is refused, a GET too."""
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if site in ("cross-site", "same-site"):
            raise _HttpError(403, "not from this app's own pages")

    def _check_origin(self) -> None:
        """A request that changes something (POST, PATCH, DELETE) carries
        the exact Origin of public_url (scheme, host and
        port). A loopback client that sends no identity header (the relay
        client, which sets it) may send this server's loopback origin.
        Anything else, a missing Origin too, is refused: the cookie is
        SameSite=Strict, and this is the second lock."""
        got = _origin_key(self.headers.get("Origin") or "")
        if got is None:
            raise _HttpError(403, "a change must carry this app's Origin")
        if got == self.fe.public_origin():
            return
        if self.client_address[0] in LOOPBACK and "Tailscale-User-Login" not in self.headers \
                and self.fe.loopback_origin(got):
            return
        raise _HttpError(403, "not from this app's origin")

    def _refuse_relay_deny(self, what: str) -> None:
        """403 for a request the relay marks `X-Tacitus-Relay-Cards: deny`
        (a device paired through the relay's origin below "all")."""
        if (self.headers.get("X-Tacitus-Relay-Cards") or "").strip().lower() == "deny":
            raise _HttpError(403, f"a device paired on the relay's origin may not {what}")

    def _refuse_code_paired(self, what: str) -> None:
        """403 for a browser that signed in with a one-time code: what
        makes, widens or removes access is for the sign-in on the owner's
        network and the pairing token, so removing a browser paired by
        mistake undoes all it could set up."""
        if getattr(self, "_credential", "") == "device":
            raise _HttpError(403, CODE_PAIRED_REFUSED.format(what=what))

    def _need_channel(self, cid: str) -> dict:
        row = self.fe.store.channel(cid)
        if row is None:
            raise _HttpError(404, "no such channel")
        return row

    @staticmethod
    def _int(query: dict, key: str, default: int | None, lo: int,
             hi: int | None) -> int | None:
        vals = query.get(key)
        if not vals:
            return default
        try:
            v = int(vals[0])
        except ValueError:
            raise _HttpError(400, f"{key} must be a number") from None
        if v < lo or (hi is not None and v > hi):
            raise _HttpError(400, f"{key} is out of range")
        return v

    @staticmethod
    def _key(val: Any) -> str | None:
        if val in (None, ""):
            return None
        if not isinstance(val, str):
            raise _HttpError(400, "thread_key must be a string")
        return val

    def _drain(self) -> None:
        """Read a small unread request body before an error answer, so
        closing the socket does not reset the connection under the client's
        read. A body over the drain limit (the pairing route's own cap
        there) is left unread."""
        if self._body_read:
            return
        self._body_read = True
        length = (self.headers.get("Content-Length") or "").strip()
        if self.headers.get("Transfer-Encoding") or not _LENGTH_RE.fullmatch(length):
            return
        n = int(length)
        if 0 < n <= self._drain_limit:
            try:
                self.rfile.read(n)
            except OSError:
                pass

    def _read_chunked(self, limit: int) -> bytes:
        """A chunked request body (a proxy may forward one). A chunk size is
        1 to 8 hex digits and nothing else (no sign, no prefix); a chunk
        that would take the body past `limit` is refused before it is read."""
        out = bytearray()
        while True:
            line = self.rfile.readline(1024)
            if not line.endswith(b"\n"):
                raise _HttpError(400, "bad chunked body")
            size_text = line.split(b";", 1)[0].strip()
            if not _CHUNK_SIZE_RE.fullmatch(size_text):
                raise _HttpError(400, "bad chunked body")
            size = int(size_text, 16)
            if size == 0:
                for _ in range(64):
                    if self.rfile.readline(1024) in (b"\r\n", b"\n", b""):
                        return bytes(out)
                raise _HttpError(400, "bad chunked body")
            if len(out) + size > limit:
                raise _HttpError(400, "the body is too large")
            data = self.rfile.read(size)
            if len(data) != size or self.rfile.readline(1024) not in (b"\r\n", b"\n"):
                raise _HttpError(400, "bad chunked body")
            out += data

    def _read_body(self, limit: int) -> bytes:
        self._body_read = True
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        if te:
            if te != "chunked":
                raise _HttpError(400, "only a chunked or a plain body is taken")
            return self._read_chunked(limit)
        length = self.headers.get("Content-Length")
        if length is None:
            raise _HttpError(400, "Content-Length is required")
        if not _LENGTH_RE.fullmatch(length.strip()):
            raise _HttpError(400, "bad Content-Length")
        n = int(length.strip())
        if n > limit:
            raise _HttpError(400, "the body is too large")
        return self.rfile.read(n)

    def _read_json(self, limit: int = MAX_JSON_BYTES) -> dict:
        try:
            body = json.loads(self._read_body(limit) or b"{}")
        except ValueError:
            raise _HttpError(400, "the body is not JSON") from None
        if not isinstance(body, dict):
            raise _HttpError(400, "the body must be a JSON object")
        return body

    def _refuse_pair_link(self, *texts: Any) -> None:
        """400 for words that hold a pairing link (PAIR_LINK_RE), before
        any of them is stored, dispatched or handed to a model; the code in
        the link is ended, since it left the screen it was made for. The
        owner's own words pass here: a message, an edit, an upload's text,
        the line typed on a card and on a Home item. A value the app or
        the assistant made (a button's value, a settings page) does not. It
        is a guard against a mistake, not a lock: a code without the
        link's `#tp=` before it is not seen."""
        codes = [c for t in texts if isinstance(t, str) for c in PAIR_LINK_RE.findall(t)]
        if not codes:
            return
        ended = sum(self.fe.store.burn_pair_codes(c) for c in codes[:8])
        self.fe.pair_link_refused(bool(ended))
        raise _HttpError(400, PAIR_LINK_REFUSED)

    # routes with bodies of their own

    def _pusher(self) -> web_push.Pusher:
        if not web_push.AVAILABLE:
            raise _HttpError(404, "web push is off: the cryptography package is missing")
        return self.fe.push

    def _push_subscribe(self, body: dict) -> None:
        """Keep a browser's PushSubscription (its toJSON()). The endpoint must
        be on a known push service and the keys well formed. A device paired
        through the relay's origin below "all" may not subscribe: the relay
        serves that page's code, and a subscription outlives the pairing."""
        if (self.headers.get("X-Tacitus-Relay-Cards") or "").lower() == "deny":
            raise _HttpError(403, "not from a device paired on the relay's origin")
        pusher = self._pusher()
        # A token change drops the old subscriptions before this one is kept.
        pusher.prune()
        endpoint = body.get("endpoint")
        keys = body.get("keys")
        if not isinstance(endpoint, str) or not pusher.allow(endpoint):
            raise _HttpError(400, "the endpoint is not a known push service")
        if not isinstance(keys, dict):
            raise _HttpError(400, "keys are required")
        try:
            web_push.check_public(web_push.unb64u(keys.get("p256dh")))
            if len(web_push.unb64u(keys.get("auth"))) != 16:
                raise ValueError("auth")
        except ValueError:
            raise _HttpError(400, "the keys are not a P-256 key and a 16-byte secret") from None
        # The relay device the subscription belongs to: the relay client's
        # mark on a relayed request, else the one the app names (a phone
        # paired for the relay, on the tailnet now). Removing the device
        # drops the subscription.
        device = self.headers.get("X-Tacitus-Relay")
        if device is None and isinstance(body.get("device"), str):
            device = body["device"]
        pusher.store.push_subscribe(endpoint, {"p256dh": keys["p256dh"], "auth": keys["auth"]},
                                    device=device if device and _DEVICE_RE.match(device) else None,
                                    pair_device=getattr(self, "_pair_device", "") or None)

    def _pair_code(self) -> None:
        """`POST /api/pair/code`, `{}`, the owner's own web chat only (a
        relayed request never reaches it): a one-time pairing code for
        another browser, as a link and the same link for a QR code
        (WebFrontend.new_pair_code). No store write but the code's hash; no
        log line names the code. 429 past the limit on new codes, 409 when
        pairing is off."""
        self._read_json(MAX_PAIR_BYTES)
        self._refuse_code_paired("make a pairing code")
        try:
            _code, link, expires = self.fe.new_pair_code("Settings")
        except PairLimit as e:
            raise _HttpError(429, str(e)) from None
        except ChatError as e:
            raise _HttpError(409, str(e)) from None
        self._json(200, {"link": link, "qr": link, "expires": expires},
                   (("Cache-Control", "no-store"),))

    def _pair(self) -> None:
        """Set the cookie: the token itself for the right token, or for a
        one-time code a cookie of this browser's own (WebFrontend.pair_browser).
        The body is read only up to MAX_PAIR_BYTES, and one attempt runs at
        a time, with a pause after a wrong token or code, so guesses come at
        most one per pause. Wrong codes close nothing: anyone who reaches
        this route could hold such a lock shut. The owner's notices go out
        once the lock is free. A caller who is not signed in learns that
        pairing is off, never why: the reason names paths."""
        body = self._read_json(MAX_PAIR_BYTES)
        fe = self.fe
        later: list[Callable[[], None]] = []
        if not fe._pair_lock.acquire(timeout=PAIR_WAIT_S):
            raise _HttpError(429, "too many pairing attempts; try again later")
        try:
            token = fe.pair_token()
            got, code = body.get("token"), body.get("code")
            if isinstance(code, str) and code.strip():
                # A one-time code: good once, for ten minutes, then burnt.
                try:
                    value = fe.pair_browser(code.strip(), self.headers.get("User-Agent") or "",
                                            later=later)
                except ChatError as e:
                    log.warning("web chat: a pairing code was not looked at: %s", e)
                    time.sleep(fe.pair_delay_s)
                    raise _HttpError(409, PAIR_OFF) from None
                if value is None:
                    fe.pair_failed(later=later)
                    time.sleep(fe.pair_delay_s)
                    raise _HttpError(401, "this pairing code was used or has expired",
                                     PAIR_CODE_AGAIN)
            elif not token or not isinstance(got, str) or not hmac.compare_digest(
                    got.strip().encode("utf-8"), token.encode("utf-8")):
                time.sleep(fe.pair_delay_s)
                raise _HttpError(401, "not the owner")
            else:
                value = token
        finally:
            fe._pair_lock.release()
            for tell in later:
                tell()
        # The same attributes for both cookies: this app's path only, never
        # read by a script, never sent from another site, over HTTPS only
        # where the chat has an HTTPS address. A paired browser's row ends
        # with the cookie (WebStore.pair_device).
        attrs = [f"{COOKIE}={value}", f"Path={self.fe.base_path or '/'}", "HttpOnly",
                 "SameSite=Strict", f"Max-Age={COOKIE_MAX_AGE}"]
        if self.fe.public_url.startswith("https:"):
            attrs.append("Secure")
        self._json(200, {"ok": True}, (("Set-Cookie", "; ".join(attrs)), ("Cache-Control", "no-store")))

    def _upload(self, channel: str | None) -> Callable[[], None] | None:
        """One `file` part or several (MAX_UPLOAD_FILES), with an optional
        `text`, `thread_key` and `nonce`: one message of the owner's.
        `channel` None is POST /api/intake, a drop with no conversation
        chosen (web_intake), which takes no `thread_key`."""
        ctype = self.headers.get("Content-Type") or ""
        try:
            parts = multipart_parts(ctype, self._read_body(MAX_UPLOAD_BYTES))
        except ValueError as e:
            raise _HttpError(400, str(e)) from None
        fields = dict(parts)
        files = [p for name, p in parts if name == "file"]
        if not files or any(p.get("filename") is None for p in files):
            raise _HttpError(400, "a file part is required")
        if len(files) > MAX_UPLOAD_FILES:
            raise _HttpError(400, f"Send at most {MAX_UPLOAD_FILES} files at once.")

        def text_of(key: str) -> str:
            f = fields.get(key)
            return f["data"].decode("utf-8", "replace") if f else ""
        text = text_of("text")
        if len(text) > MAX_TEXT_CHARS:
            raise _HttpError(400, "text is too long")
        self._refuse_pair_link(text)
        nonce = text_of("nonce") or None
        if nonce is not None and len(nonce) > NONCE_MAX_CHARS:
            raise _HttpError(400, "nonce is a short string")
        named = [(p["filename"] or "", p["data"], p.get("type") or "") for p in files]
        if channel is None:
            if text_of("thread_key").strip():
                raise _HttpError(400, "An intake starts its own conversation; it takes no thread_key.")
            row, after = self.fe.web_intake(named, text, nonce)
        else:
            row, after = self.fe.web_upload(
                channel, named, text, self._key(text_of("thread_key").strip() or None), nonce)
        self._json(200, row)
        return after

    def _app_file(self, rel: str) -> None:
        """One file of the app that the signed manifest names, its bytes as
        on disk: a phone off the tailnet takes a new release from the bot
        this way, through the relay, and checks each file against the
        manifest (docs/webchat.md, Code integrity). 404 for any other name.
        The answer is an attachment that runs nothing if opened here."""
        bundle = self.fe.bundle
        root = self.fe.webui_dir
        if bundle is None or rel not in bundle.files:
            raise _HttpError(404, "not found")
        if rel in bundle.written:
            self._send(200, bundle.written[rel], _written_type(rel),
                       (("Cache-Control", "no-store"), ("Content-Disposition", "attachment"),
                        ("Content-Security-Policy", FILE_CSP)))
            return
        target = root / rel
        try:
            if not (target.resolve().is_relative_to(root.resolve()) and target.is_file()):
                raise _HttpError(404, "not found")
            data = target.read_bytes()
        except OSError:
            raise _HttpError(404, "not found") from None
        self.fe.note_served(rel, data)  # a file changed since the bot signed it is signed again
        ctype = (STATIC_TYPES.get(target.suffix.lower())
                 or mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self._send(200, data, ctype, (("Cache-Control", "no-store"),
                                      ("Content-Disposition", "attachment"),
                                      ("Content-Security-Policy", FILE_CSP)))

    def _file(self, fid: str) -> None:
        """`GET /api/files/{id}`. A file whose id starts with
        OWNER_FILE_PREFIX (a commute's text, which may hold kept mail's facts) goes
        only where a choice on Home may be made: never to a device paired
        on the relay's origin or the hosted copy below "all", whose code
        the bot does not serve (its id is random too)."""
        if fid.startswith(OWNER_FILE_PREFIX) and not self._relay_cards_allowed():
            raise _HttpError(403, "this file opens only on your own devices")
        row = self.fe.store.file(fid)
        if not row or not row.get("path"):
            raise _HttpError(404, "no such file")
        try:
            data = Path(row["path"]).read_bytes()
        except OSError:
            raise _HttpError(404, "no such file") from None
        name = row["name"] or "file"
        ascii_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name) or "file"
        disp = (f"attachment; filename=\"{ascii_name}\"; "
                f"filename*=UTF-8''{urllib.parse.quote(name, safe='')}")
        self._send(200, data, row["mimetype"] or "application/octet-stream",
                   (("Content-Disposition", disp), ("Cache-Control", "private, max-age=3600"),
                    ("Content-Security-Policy", FILE_CSP)))

    def _events(self, query: dict) -> None:
        """The event stream: replay after Last-Event-ID (or ?since=), then
        live events, with a comment line every ping_s seconds. A client that
        closed its end is noticed within GONE_CHECK_S, so streams opened and
        dropped fast (by a relayed device, say) do not hold the connection
        slots until the next ping."""
        raw = self.headers.get("Last-Event-ID") or (query.get("since") or [None])[0]
        since = None
        if raw not in (None, ""):
            try:
                since = max(0, int(raw))
            except ValueError:
                raise _HttpError(400, "since must be a number") from None
        fe, store = self.fe, self.fe.store
        paired = getattr(self, "_pair_device", "")
        next_live = time.monotonic() + GONE_CHECK_S
        sub = store.subscribe()
        if since is not None:
            # A seq beyond the log is from another store (a reset one): the
            # stream goes on from the log's end, so live events still arrive.
            since = min(since, store.max_event_seq())
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self._common_headers()
            self.end_headers()
            self.wfile.write(b"retry: 3000\n\n")
            # Live events count from the subscription, not from now: a
            # client that acts once it reads the first line must not have
            # its event fall before a later watermark and be skipped.
            last = since if since is not None else sub.start
            if since is not None:
                while True:
                    batch = store.events_since(last)
                    for item in batch:
                        self._event(item)
                        last = item[0]
                    if len(batch) < 500:
                        break
            self.wfile.flush()
            next_ping = time.monotonic() + fe.ping_s
            while not fe._stop.is_set() and not sub.dropped:
                if paired and time.monotonic() >= next_live:
                    # On the clock, not only when no event waits: a busy
                    # chat does not keep a removed browser reading.
                    if not store.pair_device_live(paired, fe.pair_hash()):
                        break  # the owner removed this browser, or replaced the token
                    next_live = time.monotonic() + GONE_CHECK_S
                try:
                    item = sub.q.get(timeout=max(0.01, min(GONE_CHECK_S,
                                                           next_ping - time.monotonic())))
                except queue.Empty:
                    if self._client_gone():
                        break
                    if time.monotonic() >= next_ping:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        next_ping = time.monotonic() + fe.ping_s
                    continue
                if item is None:
                    break
                if item[0] <= last:
                    continue
                self._event(item)
                self.wfile.flush()
                last = item[0]
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
            pass
        except OSError:
            pass
        finally:
            store.unsubscribe(sub)

    def _client_gone(self) -> bool:
        """True when the client closed its end. An event stream's client
        sends nothing after its request, so a readable socket is one at EOF
        (or one that broke)."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and not self.connection.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):
            return True

    def _event(self, item: tuple[int, str, str]) -> None:
        seq, typ, payload = item
        self.wfile.write(f"id: {seq}\nevent: {typ}\ndata: {payload}\n\n".encode("utf-8"))

    # static files

    def _static(self, rest: str) -> None:
        root = self.fe.webui_dir
        rel = urllib.parse.unquote(rest.lstrip("/")) or "index.html"
        written = self.fe.written_file(rel)
        if written is not None:  # a file the bot writes (headers.json, the branded web manifest)
            self._send(200, written, _written_type(rel), (("Cache-Control", "no-cache"),))
            return
        parts = rel.split("/")
        if any(p in ("", ".", "..") or p.startswith(".") or "\\" in p or "\x00" in p
               for p in parts):
            raise _HttpError(404, "not found")
        target = root / rel
        try:
            inside = target.resolve().is_relative_to(root.resolve())
        except OSError:
            inside = False
        if not (inside and target.is_file()):
            # A path with no file extension is a route inside the app.
            if "." in parts[-1] and rel != "index.html":
                raise _HttpError(404, "not found")
            target, rel = root / "index.html", "index.html"
        if not target.is_file():
            if target.name == "index.html":
                self._send(200, PLACEHOLDER_PAGE, STATIC_TYPES[".html"],
                           (("Cache-Control", "no-cache"),
                            ("Content-Security-Policy", self.fe.html_csp)))
                return
            raise _HttpError(404, "not found")
        ctype = (STATIC_TYPES.get(target.suffix.lower())
                 or mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        headers: list[tuple[str, str]] = [("Cache-Control", "no-cache")]
        if ctype.startswith("text/html"):
            headers.append(("Content-Security-Policy", self.fe.html_csp))
        data = target.read_bytes()
        self.fe.note_served(rel, data)  # a file changed since the bot signed it is signed again
        self._send(200, data, ctype, tuple(headers))
