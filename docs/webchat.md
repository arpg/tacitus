# Tacitus web chat: the contract

Tacitus ships its own chat interface so an install needs no
third-party chat service. The bot process serves a small web app (a PWA) over HTTP on
loopback; the owner reaches it over their tailnet (`tailscale serve`
proxies a path on an HTTPS port of the chat's own to the port and adds
identity headers) or, off the tailnet, through a Tacitus relay that sees
only ciphertext (`docs/webchat-relay.md`). In **shadow mode**
the bot keeps its primary front end (Slack) and mirrors every
post, update, card and reaction into the web front end, and accepts
input from either side, so the owner can try the new interface against
live traffic. The security rules (who is the owner, the origin rule,
what the bot serves at all) are in docs/security-model.md, Web chat; each is
restated below where it applies.

Three parts keep this contract:

- **A. `botcore/botcore/chat/web_frontend.py`**: `WebFrontend(ChatFrontend)`,
  the store, the HTTP server and the SSE event stream. Serves the static
  UI from `botcore/botcore/chat/webui/`.
- **B. `botcore/botcore/chat/webui/`**: the static web app (no build step:
  `index.html`, `app.js`, `app.css`, `manifest.webmanifest`, `sw.js`, icons).
- **C. `botcore/botcore/chat/shadow_frontend.py`**: `ShadowFrontend(ChatFrontend)`,
  a composite that drives a primary and mirrors into a shadow; the
  `load_frontend` wiring.

Code rules (from `.claude/CLAUDE.md`): no new third-party dependency for
A or C (stdlib `http.server`, `sqlite3`, `json`, `threading`; SSE, not
websockets); no real names, addresses or mail text in code, tests, commit
messages or PR text; comments in present tense; tests beside the existing
ones in `tests/`; the root `CLAUDE.md` is the EA's operating file and is
not edited here.

## Config

The chat block (`~/.ea-private/chat.json` for owner processes, read by
`preprocessor/ea_config.get_chat`; `ea-config.json` otherwise). The bot
serves the web chat only from the owner-private file
(`ea_config.get_chat_source` tells, and `chat.load_frontend` passes
`trusted_config`); a block from `ea-config.json` builds a front end whose
start() refuses (Identity and auth):

```json
"chat": {
  "frontend": "slack",
  "shadow": "web",
  "web": {
    "bind": "127.0.0.1",
    "port": 8470,
    "base_path": "/chat",
    "public_url": "https://<host>.ts.net:8444/chat",
    "tailscale_login": "<owner login as tailscale serve reports it>",
    "trust_tailscale_header": true,
    "unix_socket": "<private_dir>/webchat-serve.sock",
    "tailscale_header_tcp": "auto",
    "pair_token_file": "<private_dir>/webchat-pair.token",
    "backfill_days": 7
  }
}
```

`"frontend": "web"` with no `shadow` runs the web front end alone, with
the Scheduling channel; `"sched": false` in the web block leaves it out
(Implementation notes, Channels and ids). `"quick_answers": false` in the
web block turns off the bot's quick answers (Quick answers, below), as
the Settings switch "Answer done, cancel and try again at once" does;
they run only where the web chat runs alone. An
optional `notify` map takes the notifier's channel keys and names a web
channel for each (`{"personal": {"channel": "dm"}}`); a key it does not
name posts to the EA channel, and `scheduling` (the proactive
scheduler's and the calendar checks' notices) to the Scheduling channel
while the store holds it (CLI senders). The mail digests' keys
(`mail-digest`, `list-digest`, `admissions-digest`, `briefing-preview`)
always post to the digest channel, whatever the map says. An
optional `push_subject` key (a `mailto:` or `https:` URL) is the contact
the push services see (Notifications, below). An optional `notify_push`
block says which bot posts notify the owner's devices (Notifications,
below):

```json
"notify_push": {"briefings": true, "replies": true, "rooms": true, "quiet": "queue"}
```

`briefings` (default true) pushes the morning briefing and the afternoon
update (with Home on, the one push that says Home has it: Home, below); `replies` (default true) pushes the bot's answer in a
conversation you wrote in, in the EA and scheduling channels; `rooms`
(default true) does the same in the project rooms; `quiet` is `"queue"`
(the default: those three wait for the end of your quiet hours) or
`"send"` (they go at once). A key left out keeps its default. Cards, the
DM (its cards are items on Home) and alerts push whatever the block says. The app's Settings dialog
(Notifications) changes the block: the bot writes it into the
owner-private `chat.json` and pushes by it at once (`/api/settings/notify`,
HTTP API). An optional `home` block,
`{"briefing": "both" | "home" | "post", "one_list": true | false, "cards": "thread" | "dm"}`, is
Home's (Home, below): whether the briefing posts in Ask Tacitus with a
copy for Home (the default), goes to Home alone or only posts, where a card the
owner asked for goes (`cards`: `"thread"`, under the reply, or `"dm"`, in
Home's item; Where you answer, below; with no `cards`, a new install's
store says `"thread"` and one from before the choice `"dm"`; `one_list`
is always on, and a stored `false`, the old In Action requests, keeps its
cards gathered, `"dm"`); the app's Settings (Home) writes it the same
way. The keys an older Home had (`tone`, `push`, `evening`) are read by
nothing and kept as they are. `"registry": "off" | "shadow"` (off by default, set by hand, kept by
a Settings save and never shown there) runs the item registry in shadow
on Home's tick: it logs where Home's lists disagree with the items and
changes nothing Home shows (docs/ARCHITECTURE.md, One item). An optional `relay` block
turns on the relay (`docs/webchat-relay.md`, Config); it counts only from
the owner-private `chat.json`.
`"shadow": "web"` with any primary wraps the primary in `ShadowFrontend`.
`FRONTENDS` in `preprocessor/chat/__init__.py` gains `"web"`.
`get_chat` defaults every `web` key (port 8470, base_path `/chat`, bind
loopback, trust_tailscale_header true, backfill_days 7, sched true). `public_url`
carries the chat's own HTTPS port: one app per origin (Identity and
auth). The store is `<private_dir>/webchat.sqlite`
(owner process) or `<ea_dir>/state/webchat.sqlite` otherwise; a
`store_path` key overrides.
`backfill_days` is the history a shadow copies in when the bot starts
(see Shadow mode); 0 copies none. `peer_connections` (default 8, 0 to
64) is the most open connections one address other than loopback may
hold; 0 lifts that cap, for a proxy that limits each client itself
(the Docker setup writes 0, since every request there comes from the
proxy's address).

## Identity and auth

docs/security-model.md, "Web chat", has the design and its Figure 4,
the sign-in decision as a picture; docs/security-owner-steps.md, step
3, has the switch to the private socket.

One owner, one bot. Standalone, `owner_id = "owner"` and
`bot_user_id = "bot"`. A request is the owner when either holds:

1. Header `Tailscale-User-Login` equals `tailscale_login`, on a
   connection proven to be tailscale serve's (`login_refusal`). tailscale
   serve sets the header and strips a client-supplied one; the proof is
   about the connection. On the Unix socket (Linux, `unix_socket`, by
   default `webchat-serve.sock` beside the store in the owner-private
   directory) the kernel names the connecting process (`SO_PEERCRED`),
   which must be root and the Tailscale daemon (`tailnet_source.unix_peer`,
   `is_daemon`). On loopback TCP, which every local process (and a page
   that rebinds a name to 127.0.0.1) reaches, the client end of the TCP
   connection, found in `/proc/net/tcp` and `/proc/net/tcp6`, must belong
   to tailscaled's uid (`peer_uid`, `tailscaled_uid`), the connection must
   still be up after that lookup (`connection_up`), tailscaled must use a
   TUN device, and its release must be one the chat lists as safe over TCP
   (`DIAL_SAFE`) unless the assistant's account cannot use tailscaled's
   local API (`resident_blocked`: the socket's directory refuses it, the
   daemon started after the root step's drop-in denied it, and it opens no
   proxy listener). `tailscale_header_tcp` (`"auto"`,
   `"on"`, `"off"`) says whether the header counts over TCP at all;
   `"auto"` stops taking it once tailscale serve routes the chat to the
   Unix socket. An install whose store, made before this code, holds
   messages keeps the header over TCP on the earlier checks for seven days
   from its first start on this code (`TCP_GRACE_S`, the meta key `tcp_header_grace_from`),
   with a red status light condition and a must-read notice
   (`signin-grace`) that name the two steps and the end date; a new
   install gets none. Then the request must come from another device of the
   tailnet (`tailnet_source.refusal`): tailscaled 1.98 or newer, and an
   `X-Forwarded-For` that tailscale serve set to an address in the
   tailnet's ranges that is none of this machine's (its tailnet addresses
   from `tailscale status --json`, run as the owner and kept a minute;
   loopback; an interface address). A browser on the bot's own machine
   therefore pairs once with the token. On macOS there is no Unix socket
   (the standalone app's extension runs in a sandbox that refuses it one)
   and no `/proc`: the client socket comes from the kernel's socket list
   (`net.inet.tcp.pcblist_n`, `mac_peer.client_socket`); root must have
   made it, and the process that last used it must be, at that moment,
   Tailscale's daemon running as root from its installed path (the
   standalone app, its signature checked, or tailscaled started with
   sudo from folders root alone may change;
   `mac_peer.opened_by_tailscale`). The checks after that are the same as
   on Linux over TCP, with one rule narrower: on a Mac only a release on
   the shared list (`DIAL_SAFE`) counts, and no proof lifts that rule
   (`resident_blocked` is False there; docs/macos-compat.md, D). So on
   today's releases a Mac pairs by code, and the header starts to count
   with no further step once a listed release runs there. A Mac install
   gets no grace (it never took the header before, and a grace mark from
   a store brought over from Linux does not apply). With the App Store app, on
   other systems and with `"trust_tailscale_header": false`, this path is
   off. Only the HTTP(S) proxy form of `tailscale serve` fronts the chat:
   a raw TCP forward (`--tcp`) would pass any tailnet peer's header
   through on tailscaled's own connection. A request on the
   Unix socket may arrive without the base path (tailscale serve's
   `--set-path` can take it off before a `unix:` target); the chat puts it
   back. tailscale serve's proxy sets `X-Forwarded-For` for every target;
   a request without it is refused there too (the cookie still works), so
   a serve release that left it out would refuse every header, never take
   one. The switch is read from `tailscale serve status --json`, a
   handler's `Proxy` naming `unix:<path>`; a config the chat cannot read
   that way leaves "auto" on TCP, with its rules and the light's warning.
   Or:
2. Cookie `ea_web`: the pair token, or the cookie of a browser paired
   with a one-time code. `POST /api/pair` with `{"token": "..."}`
   matching `pair_token_file` sets the token as the cookie; with
   `{"code": "..."}`, a one-time pairing code (below), it sets a cookie
   of that browser's own. Both have the same attributes: `Path` the
   app's base path, HttpOnly, SameSite=Strict, a year's `Max-Age`,
   Secure when `public_url` is https, no `Domain`. A token file shorter
   than 16 characters is refused with a log line, and with no token
   neither cookie signs in.

**Pairing.** A one-time pairing code pairs one browser, once, within ten
minutes (`PAIR_CODE_TTL_S`), and the long-lived token file stays as it
is. Only the owner makes one: the owner's own web chat (Settings, then
Pair a browser: `POST /api/pair/code`, which a relayed request never
reaches) or the owner's command `python3 scripts/webchat-pair.py` in a
terminal (it refuses any process that is not the owner's, and a run
whose output is not a terminal). The answer is a link to `public_url`
with the code in the fragment (`#tp=<code>`, so no server or proxy log
holds it) and the same link for a QR code (`qr.js`; the command draws it
with `relay_qr.terminal`). The store keeps only each code's hash
(`pair_codes`), in the owner-private directory the assistant's account
cannot open, and no log line names a code. The app takes the code from
the fragment, drops it from the address, and posts it to `/api/pair`;
the bot marks it used in the same step it checks it, so a second browser
with the same link gets 401 with the way to a new code. The pairing
lock and the pause after a wrong attempt apply as for the token. On a
Mac, and for a browser on the bot's own computer, this is the usual way
in.

*Limits.* One code is live at a time: a new one ends the one before.
At most `PAIR_MINT_MAX` (6) are made in ten minutes; the next answers
429 (the command says the same in words). A code's deadline is kept on
the wall clock and on the monotonic clock, with the mint's reading of
each, and a spend needs all four to agree: a wall clock stepped back
extends nothing, and a restart of the computer ends the code. A start of
the web chat ends the unspent code too. A code row from before these
columns is refused.

*Paired browsers.* A code gives the browser a cookie of its own,
`dv1.<id>.<secret>`: a random id and a random secret, with a row in the
store's `pair_devices` that holds the secret's hash, when it was paired
and last seen (written at most every five minutes), a label from the
User-Agent's families ("Safari on iPhone", never the header), the
surface that made its code, and the hash of the pairing token at that
time. The row is checked on every request. Settings, then Paired
browsers (`GET /api/pair/devices`) lists them with Remove
(`POST /api/pair/devices/remove`): the removed browser's next request
gets 401, its open event stream ends within a second (the stream asks
on the clock, however fast events come), and its push subscriptions go.
The code is spent and the row made in one transaction, and no row is
made without the hash of the token. Browsers paired
with the long-lived token keep the token as their cookie and show as one
row: the server cannot tell them apart. Replacing the token file signs
them out, and every paired browser with them (each row names the token
it was paired under). A row ends a year after the pairing, with its
cookie. A relayed request reaches none of these routes
(`relay_client.DENIED_PREFIXES`, and the 403 below).

*What a paired browser may not do.* A browser that signed in with a
one-time code reads and chats as the owner does, and acts on cards. It
does not make, widen or remove access: it makes no pairing code, removes
no browser but itself, sends no change to `/api/relay/...` (pairing a
phone, a handoff, approving or revoking a device) and saves no settings
page. Each answers 403 with the reason and where to do it. Those need
the sign-in on the owner's network or the token cookie. So Remove undoes
a mistaken pairing whole: the browser left no code, no device and no
setting behind. `/api/me` says `code_paired`, and Settings there offers
no Pair a browser and Remove on its own row only. The store also removes
with a browser each one whose row names it as `parent`, and the unspent
codes that name it; no route writes such a row.

*The record.* Each code made, each pairing and each removal writes one
line to the bot's log and to `webchat-pairing.log` beside the store
(mode 0600; it names the surface, "Settings" or "the command", and the
browser's label and id, never a code, a hash or a cookie). A pairing
also tells the owner once, as a must-read notice on the status light
(`browser-paired`) and a post in the DM: "A browser (Safari on iPhone)
was paired with Tacitus at 14:05 on 3 March. If that was not you, open
Settings, then Paired browsers, and tap Remove beside it". The notices
are posted once the pairing lock is free. A wrong code waits the pause
and closes nothing: a code is 24 random bytes, so the pause and the one
attempt at a time are the whole limit, and no caller of the open pairing
route can shut pairing for the owner. Five wrong codes in ten minutes
write one line to the pairing log per ten minutes, with the count since
the web chat started, and tell the owner (`pairing-attempts`): never
while such a notice waits unread, and at most once a day. One writer
rotates and writes the pairing log at a time, and each write sets its
mode again.

*A pairing link in the chat.* The composer sends no text that holds a
pairing link, and the server refuses one in the owner's own words (a
message, an edit, an upload's text, the line typed on a card or on a
Home item; 400, `PAIR_LINK_REFUSED`) before it stores, dispatches or
hands on a word, and ends the code in it. A value the app or the
assistant made (a button's value, a settings page) is not read for one.
This is a guard against a mistake, not a lock: a code pasted without the
link's `#tp=` before it is not seen. The pairing log takes one line a
minute for such refusals. `signin_addresses.redact` leaves a
pairing link out wherever it leaves a sign-in address out (the store's
`owner_text` filter, the bot's log, the thread history, the briefing's
chat read, exports, titles and the conversation index), in time in
proportion to the text's length. On any other front end (Slack, or the
primary beside the web chat in shadow mode) the server cannot refuse the
message, so the bot answers it itself as the first step of the turn's
gate (`chatbot/rooms.py`, `_handle_pair_link`): a warning that says how
to make a new code, no model turn, the code ended where the bot serves
the web chat's store, and the message replaced by its text with the link
left out where the front end lets the bot change it; where it does not,
the warning asks the owner to delete the message. The gate answers only
a message the owner sent (the live handler, the restart catch-up and a
replayed turn note each one, `chatbot/turns.py` `_OWNER_SENT`). A turn
the bot built (a hand-off, a scheduling follow-up, a card's turn) quotes
text from mail, so text there that reads as a pairing link or a sign-in
address is no paste of his: the turn runs on its text with each one left
out (`signin_addresses.redact`), and the bot's own post stays as it is. The
Pair a browser dialog clears its link and QR code when it closes.

*The command's store.* `scripts/webchat-pair.py` opens the store
writer-only, without `start()`'s checks, so `new_pair_code` and
`pair_browser` make them (`pair_refusal`): a chat block that is not the
owner's, a store or token where another user could reach it, or no
token, and no code is made or spent; the command prints why, and the
server answers 409 without the reason (it names paths, and the caller of
the pairing route is not signed in); the reason is in the bot's log.

Anything else: 401 JSON `{"error": "not the owner"}`. When the header
named the owner's login and the peer check refused it on a Mac, the body
adds `"hint"`: the header is trusted there only from Tailscale running as
root, so with the App Store app pair this browser with the token
(`MAC_HINT`); on a host that is neither Linux nor macOS it says the
header is trusted on those two only (`HEADER_OFF_HINT`). When tailscaled's connection carried the owner's login
but the request did not pass the checks of item 1, the hint says which
(this computer, outside the tailnet, no source device, a daemon that
could not be read, too old, in userspace networking mode, or a release
the chat does not trust over TCP while the assistant can use
tailscaled's local API, with the two ways out) and to pair, naming where
the token is (`~/...` under the owner's home); the bot logs each reason
once, and the doctor's `web chat: Tailscale sign-in` row and the status
light say which way the sign-in runs and the fix. Static files are
served without auth; every `/api/` route needs it.

Before auth, every `/api/` request (the origin rule; one app per
origin, so a deck on another port of the host is another origin):

- `Host` is exactly `public_url`'s host and port, or `127.0.0.1`,
  `[::1]` or `localhost` with the server's port; else 421.
  On the Unix socket, on the Tailscale daemon's own connection, the
  name is the one `X-Forwarded-Host` the daemon sets (it sends `Host:
  localhost` there); everywhere else `X-Forwarded-Host` is ignored. The
  doctor's `web chat: direct address` row asks `public_url` for an API
  answer with no sign-in: 401 passes, 421 fails.
  The bot's log says once why a request on the socket got 421: the
  daemon named a host that is not `public_url`'s, or the request carries
  `X-Forwarded-Host` on a connection that did not pass as the daemon's
  (with the peer's uid). The doctor's request comes from this computer,
  so the bot may log one line "the Tailscale login header did not count:
  this request came from this computer" per start; that line is expected
  and the row still passes.
- `Sec-Fetch-Site` of `cross-site` or `same-site` is refused (403), a
  GET too.
- A POST, PATCH or DELETE carries an `Origin` equal to `public_url`'s
  scheme, host and port; a missing one is refused (403). A loopback client
  that sends no identity header (the relay client) may send the server's
  loopback origin, `http://127.0.0.1:<port>`.

The bot serves only a trusted block (`trusted_config`), a store
directory of mode 0700 and a store and token file of mode 0600 that it
owns, outside the resident's tree (`untrusted_roots`:
`chat.untrusted_roots()`, the EA tree and the resident's home). Else
start() sets `refused` and logs why: standalone it raises ChatError, and
under a ShadowFrontend the composite switches the shadow off
(`shadow_off`) and the bot runs on the primary alone.

## Store (SQLite)

- `channels(id TEXT PK, name TEXT, kind TEXT, archived INT, description TEXT, muted INT)`;
  kind is `main`, `sched`, `dm`, `room` or `digest`. A store from before
  the mute takes the column with its digest channels muted (Muted channels).
- `messages(seq INTEGER PK AUTOINCREMENT, channel TEXT, id TEXT, thread_key TEXT,
  author TEXT, kind TEXT, text TEXT, card TEXT, file TEXT, reactions TEXT,
  posted_at REAL, updated_at REAL, history INT, edits TEXT, deleted_at REAL,
  owner_reactions TEXT, UNIQUE(channel, id))`.
  `author` is `bot` or `owner`; `kind` is `message`, `card`, `status`
  (a card replaced by its final line) or `file`; `card`/`file`/`reactions`
  are JSON text or NULL. `history` is 1 on a row copied from the
  primary's past (Shadow mode); such a row never counts as unread. The
  owner's own actions (below) use the last three: `edits` is the edit
  history, a JSON list of `{"text", "at"}` (the text an edit replaced, and
  when); `deleted_at` is set when the owner removed the message;
  `owner_reactions` is a JSON list of the owner's reactions, apart from
  `reactions`, the bot's status marks, which the thread states read. A
  store from before gains the three columns on open.
- `messages_fts`: the search index, an FTS5 table (`unicode61`, diacritics
  removed) with one row per message, rowid = `seq`, holding its text. The
  store writes it beside each insert and each change of a text, never
  through a trigger, so a process whose SQLite lacks FTS5 still writes the
  store; an index whose row count differs from `messages` (a store from
  before it, or rows such a process wrote) is built again when a store
  opens. Without FTS5 the table is not made and search reads `messages`
  with LIKE.
- `events(seq INTEGER PK AUTOINCREMENT, at REAL, type TEXT, channel TEXT,
  id TEXT, payload TEXT)`: the SSE log; `type` is `message`, `update`,
  `reaction`, `card`, `status` (a card's final line), `file`, `channel`,
  `thread_state`, `release`, `read`, `light` (the status light), `home`
  (Home changed), `home-item`, `acted` (the owner pressed
  a card or set an answer: `{"channel", "thread_key"}`, Recent).
- `light_notices(id INTEGER PK AUTOINCREMENT, kind TEXT, text TEXT, at REAL,
  read_at REAL)`: the alerts the owner must read, kept for the status
  light until marked read (Status light); the `meta` rows `light_memory`
  (what the light showed, since when, what pushed and what cleared) and
  `light_tick` (when the bot's light last looked) beside them. Home's
  records are `meta` rows too: `home:closure-week` (last week's lines for
  This week), `home:sig` (what the last `home` event said), `home:report:<agent>`
  (the briefing text handed to Home) and `home_tick` (when Home last
  looked) (Home).
- `reads(channel TEXT PK, seq INT)`: each channel's floor, under which
  every message is read; `thread_reads(channel TEXT, thread_key TEXT,
  seq INT, PK(channel, thread_key))`: each thread's read mark above it
  (Unread). The index `messages_author(channel, author, seq)` serves the
  counts; `messages_owner(posted_at)`, over the owner's messages alone,
  serves Recent.
- `owner_acts(channel TEXT, thread_key TEXT, at REAL)`: when the owner last
  pressed a card in a conversation or set its answer, one row each
  (Recent).
- `files(id TEXT PK, channel TEXT, name TEXT, path TEXT, mimetype TEXT, size INT, at REAL)`;
  uploads land under `<store dir>/webchat-files/`.
- `scheduled_posts(id INTEGER PK AUTOINCREMENT, channel TEXT, text TEXT,
  due_at REAL, created_at REAL)`: the bot's posts queued for a later
  moment (a scheduled alert on the web chat alone, CLI senders).

Standalone ids: messages `w<seq>`, threads `t<seq of the parent>`,
rooms `r<n>`, files `f<n>`. In shadow mode every id is the primary's
(see Shadow mode); the web store never mints one. A store that took in
history kept under other ids keeps those thread keys and message ids
under the web chat's channel ids, and the `meta` row `channel_redirects`
maps each old channel id to its new one (Implementation notes,
Redirects).

The store and the files beside it (the uploads, `thread-state-labels.jsonl`,
`webchat-owner-ids.json`, `webchat-vapid.json`, the relay key file and the
pairing token) are the web chat's whole state. `scripts/webchat-backup.sh`
snapshots them each night into `<private dir>/backups/webchat/<date>/`
(docs/SETUP.md, Web chat, Backups); the store goes through SQLite's backup
API, never a copy of the live file.

## Message JSON (one shape everywhere: REST and SSE)

```json
{"seq": 12, "channel": "C1", "id": "w12", "thread_key": "t12",
 "author": "bot", "kind": "message", "text": "markdown...",
 "card": null, "file": null, "reactions": ["eyes"], "owner_reactions": ["+1"],
 "deleted": false, "posted_at": 1761900000.0, "updated_at": 1761900000.0, "reply_count": 3}
```

`owner_reactions` are the owner's own (`+1`, `white_check_mark`, `heart`,
`eyes`, `joy`); `deleted` is true for a message the owner removed, whose
text is then "" (The owner's own actions).

`card` is the `ConfirmationCard` as JSON (`dataclasses.asdict`; see
`botcore/botcore/chat/cards.py`: title, fields, body, quoted, actions,
selects and the rest as they are), with `locked: true` when the press of
its kind passes the confirmation gate (`action_requests.GATED`, the one
list of those kinds; the app draws the lock from this mark and keeps no
list). `file` is `{"id","name","url","mimetype","size"}`; a PNG,
JPEG, GIF or WebP kept here also has `width` and `height`, in pixels as a
browser shows it (a phone photo turned as its Exif says). The bot reads
them once from the file's first bytes (`picture_size.py`), and the page
keeps that room, so a picture that loads late moves nothing under it. A
record without them (an older file, or bytes that leave any doubt) draws
as the picture loads.
`reactions` is a list of `Status` values (`types.py`), the strings as
Slack names (`eyes`, `hourglass_flowing_sand`, `white_check_mark`, `x`,
`warning`, `double_vertical_bar`, `question`).

Text is Markdown, as `chat.text.mrkdwn_to_markdown` makes it from the
core's Slack mrkdwn (`**bold**`, `*italic*`, `` `code` ``, fenced code,
`- ` lists, `> ` quotes, `#` headings, `[text](url)`, `:emoji_name:`
shortcodes). The UI renders that
subset and escapes everything else; it never injects HTML from text.

## HTTP API (every path under `base_path`)

| Verb | Path | Body / result |
|---|---|---|
| GET | `/api/me` | `{"owner": "...", "bot": "...", "public_url": ..., "push": bool, "relay": bool, "card_actions": bool, "owner_routes": "all" \| "handoff" \| "none", "handoff": bool, "bundle": "<hash>", "rooms": bool, "claude": bool, "settings": ["notify", "routing"]}`; `owner_routes` is which device routes this request reaches (`"all"` in the owner's own web chat, `"handoff"` through the relay from an approved phone paired on the bot's own origin, `"none"` from any other device; `docs/webchat-relay.md`, the relayed owner routes), `handoff` whether "A computer" works from here now; `bundle` is the bundle hash the bot signs now, "" when it signs none (Code integrity); `rooms` whether the install's mode opens project rooms (the collaborator mode; the app shows its New room button only then); `claude` whether Claude is set up on the computer (the app shows a conversation's Claude button only then); `settings` names the settings pages the host registered; `light` whether the bot runs the status light (Status light); `home` whether it runs Home (Home); `apps` the app's address at each origin it runs at, and `passkeys` where the passkeys for Send were made (A passkey for Send); `brand` the names the app shows, `{"product", "assistant", "engine", "powered_by", "manifest"}`, with `manifest` the branded web manifest's name or null (docs/brand.md) |
| GET | `/manifest.sig.json` | the signed manifest of the app's files, without auth (Code integrity); 404 when the bot signs none |
| GET | `/api/bundle` | the same document, for the owner: the route the relay reaches |
| GET | `/api/app/{file}` | a file that the signed manifest names, its bytes as on disk (`headers.json` as the bot writes it), as an attachment with the sandbox policy and the type of its name; 404 for any other name. A phone off the tailnet, or on the relay's origin, takes a new release here, through the relay (Code integrity) |
| GET | `/api/channels` | `[{"id","name","kind","archived","description","muted","color","last_at","unread","unread_threads","as_of"}]`; `color` is a room's (Rooms; "" for a fixed place); `unread_threads` maps each thread with unread messages to its count, `unread` is their sum, and `as_of` is the last event the counts take in (Unread); a row the app leaves out also has `"hidden": true` (Debug mode), and the health room's has `"diagnostic": true` in any mode (it is no project: Debug mode); the DM's row also has `waiting`, the cards there whose buttons still act (Action requests); a project room's row also has `project`, `{"id", "name"}` (Home beside the conversation) |
| PATCH | `/api/channels/{ch}` | `{"color"}` alone → the room's row with that color, one of `ROOM_COLORS` in any case (400 for another color or a fixed place, 404 for an unknown place; a `channel` event when it changed; the same color answers the row as it is). `{"name"}` → the room's row: the owner renames a room (Rooms). Its spaces are collapsed and a leading `#` dropped; 400 for an empty name, one over 60 characters or one with a control character, and for a fixed place (kind `main`, `dm`, `sched` or `digest`); 404 for an unknown room; 409 for a name another channel has; the same name answers the row as it is. A chat action: a relayed device that may chat may take it |
| POST | `/api/channels/{ch}/archive`, `/api/channels/{ch}/unarchive` | `{}` → the room's row with `archived` set or cleared; a room in that state already is answered as it is. 400 for a fixed place, 404 for an unknown room. A chat action, as the rename |
| POST | `/api/channels/{ch}/mute`, `/api/channels/{ch}/unmute` | `{}` → the channel's row with `muted` set or cleared; a channel in that state already is answered as it is. 400 for the EA channel and the DM, 404 for an unknown channel. A chat action, as the rename (Muted channels) |
| GET | `/api/channels/{ch}/threads?limit=50&before=<seq>` | thread parents, newest first, each with `reply_count`, `last_at` and the thread's state: `state`, `state_by`, `state_reason`, `state_at`, `stale` (State); `title` on a conversation the owner named (Recent); `waiting`, the cards there that wait for a tap, and `cards`, those cards whole; `last` on a thread with replies, its newest one (`author`, `kind`, one line of it as `text`, `at`), for the reply line (Threads) |
| GET | `/api/everything?limit=50&before=<seq>` | `{"threads": [...], "as_of"}`: Everything's list (Home beside the conversation, Everything), one snapshot. `threads` is the threads of the EA channel and of every room that is not archived (a muted one too), and Scheduling's that wait on the owner (`needs_you`, or a card that waits for a tap), never the DM's, the digests' or the health room's (in any mode: Debug mode); each a threads row (with its `channel`), newest first message first, `limit` (1 to 200) of them before the first message `before`. It moves no read mark |
| GET | `/api/recent?limit=20` | `{"threads": [...], "as_of"}`: Recent, the conversations the owner worked in, his newest own act first, one snapshot whose `as_of` is the last event it takes in; each a threads row with its `channel`; `limit` 1 to 50 (Recent). It moves no read mark |
| GET | `/api/requests?limit=40` | `{"waiting": [...], "done": [...], "as_of"}`: Action requests as blocks, one snapshot. Each a message JSON (a card, a status line, or a thread's first plain message) with `waiting`, the folded words `action`, `who`, `what`, `when`, `urgency` (`overdue`, `soon`, `calm`) with `why` (`due`, `starts`, `expires`, `waited`, "") and `at`, `project`, and `origin` (`{"channel", "thread_key", "kind", "name"}`) for a card that names its conversation; `working` for a status line that says Tacitus is acting on the press (listed with the waiting ones, never counted as waiting), `next` for one that links to another request in the place, and `lines`, the bot's lines that belong to it (`{"id", "text", "posted_at"}`, by tag); waiting ones (at work first) by urgency, then newest first; `done` newest first, `limit` (1 to 200) at most. It moves no read mark (Action requests) |
| GET | `/api/needs` | `{"threads": [...]}`: the conversations whose state is `needs_you` and not on the stale shelf in channels that are not archived, less what waits on a tap (Action requests), each a threads row with `channel_name` (and `title`, as there); newest first; at most 200; it moves no read mark (State). `needs` is never a channel id |
| POST | `/api/threads/{ch}/{thread_key}/state` | `{"state": "done" \| "needs_you" \| "waiting", "bulk"?: true}` → the thread's row as the threads route gives it, with `channel_name`: the owner's override (`state_by` `owner`), until a new message lands in the thread; `bulk` is one tap for many threads, which Recent does not count; 400 for another state, 404 for an unknown thread. A chat action: a relayed device that may chat may take it (State) |
| GET | `/api/channels/{ch}/threads/{thread_key}` | the thread, oldest first, parent first; like every GET, it moves no read mark |
| POST | `/api/channels/{ch}/threads/{thread_key}/read` | `{"upto"?: <seq>}` → `{"channel", "thread_key", "unread", "unread_threads", "as_of"}`, the channel's counts: the owner read the thread, up to `upto` (the newest message the app shows) or its newest message; the mark never moves back. A move that changes the counts appends a `read` event with the same body. A message id names its thread; 400 for an `upto` that is not a whole number of 0 or more, 404 for an unknown channel or thread. A chat action: a relayed device that may chat may take it (Unread) |
| POST | `/api/channels/{ch}/messages` | `{"text", "thread_key"?}` → the stored owner message; dispatches an `InboundMessage`. With no `thread_key` it starts a stored thread of its own (the conversation's box); with one it replies there (an open thread's box). Posted to the DM, which takes button presses only, the message starts a new conversation in the EA channel instead, and the answer is that message (Action requests); an upload likewise. A new thread (no `thread_key`) in the EA channel whose words name a project with an open room answers with `suggest`, `{"channel", "project", "name"}` (Home beside the conversation) |
| GET | `/api/search?q=<text>&channel=<id>&limit=50` | `{"results": [{"channel", "channel_name", "thread_key", "thread_title", "id", "author", "kind", "posted_at", "snippet"}], "mode": "fts5" \| "like"}`: the messages that hold every word of `q`, newest first, a removed one left out; `channel` optional (404 for an unknown one), `limit` 1 to 200; `snippet` is at most 160 characters on one line around the first hit; `thread_title` is the name the owner gave the conversation, else its first message's card title or first line. 400 for an empty `q` or one over 200 characters. A GET: a relayed device that reads may search (The owner's own actions) |
| GET | `/api/find?q=<text>&limit=6&tz=<zone>` | `{"states": [...], "items": {"rows", "n"}, "people": {"rows", "n"}, "conversations": {"rows", "n"}, "messages": {"rows", "n"}}`: Find or ask's rows (Find or ask): each kind's best `limit` rows (1 to 30) and how many fit. An item is `{"kind": "item", "ref", "title", "detail", "state": "open" \| "waiting" \| "closed", "on_home", "rank", "at"?, "by"?}`, a person `{"kind": "person", "title", "detail", "rank"}`, a conversation `{"kind": "conversation", "channel", "channel_name", "thread_key", "title", "at"}`, a message a search hit. `states` are the state words taken as a filter. 400 for an empty `q` or one over 200 characters. A GET: a relayed device that reads may ask |
| POST | `/api/messages/{ch}/{id}/react` | `{"emoji"}`, one of `+1`, `white_check_mark`, `heart`, `eyes`, `joy` (or its glyph) → the message JSON: the owner's reaction toggled, with a `reaction` event; 400 for another emoji, 404 for an unknown message, 409 for a removed one |
| PATCH | `/api/messages/{ch}/{id}` | `{"text"}` → the message JSON with the new text, the old one kept in `edits`, `updated_at` raised and an `update` event; the owner's own text message only (403 for the bot's, 400 for a card or a file), in its first 15 minutes (409 after, with a plain error), 409 for a removed one |
| DELETE | `/api/messages/{ch}/{id}` | → the message JSON, `deleted` true, text "" (`edits` and `owner_reactions` dropped), with an `update` event; the same rules as PATCH; a removed message answers as it is |
| POST | `/api/channels/{ch}/files` | multipart `file` (one part, or up to 10 parts in order), optional `text`, `thread_key`, `nonce` → the stored `file` message of the first file, which carries the text; each other file is a `file` message of its own after it in the same thread (the stream brings them); dispatches one `InboundMessage` with `files=[FileRef, ...]`, every file in order. A `nonce` the browser sent before answers the same row and dispatches nothing, as for a message; 400 for more than 10 files |
| POST | `/api/intake` | a file dropped with no conversation chosen (Filing a dropped file): multipart `file` (1 to 10 parts), optional `text`, `nonce`, no `thread_key` (400) → as `/api/channels/{main}/files` with no thread: the stored `file` message of the first file, a new conversation in the EA channel; the dispatched message carries `raw["intake"]`, and the bot answers in that conversation with one receipt per file. 503 with no EA channel |
| GET | `/api/files/{id}` | the bytes, `Content-Disposition: attachment`; a file whose id starts with `owner-` (a commute's text for Copy for Claude, The commute) only to a request that may act on a card, 403 to a device below "all" |
| POST | `/api/cards/{ch}/{id}/actions` | `{"action_id", "value"?, "selected"?, "text"?}` → `{"ok": true, "trigger"}`; dispatches an `ActionEvent` (`source` `button` or `select`); `text` is the owner's line, kept on one line of 300 characters at most and only for an action the card stored with `ask` |
| GET | `/api/events` | SSE; `Last-Event-ID` or `?since=<seq>` replays from that seq; `id:` is the event seq; `event:` is the type; `data:` is the message JSON (`channel` events carry the channel row, `light` events the status light's summary as `GET /api/status` gives it, without `details` (Status light), `home` events `{"at"}` or `{"report"}` (Home changed; each app reads `/api/home` again for its own zone), `thread_state` events `{"channel", "thread_key", "state", "by", "reason", "at", "stale", "tap"}` (`tap`: the state says only that a card waits, Action requests), `release` events `{"bundle"}` when the bot signs a new release of the app, `read` events `{"channel", "thread_key", "unread", "unread_threads", "as_of"}` when a thread read on some device changes the channel's counts, `thread_key` "" for the whole channel); a `ping` event (no `id:`) at the start and every 20 s, by which the app knows its stream lives and opens a silent one again |
| POST | `/api/pair` | `{"token"}` or `{"code"}` → sets the cookie (the token, or a paired browser's own); 401 for a wrong one, 429 when another attempt holds the lock for ten seconds, 409 when pairing is off |
| POST | `/api/pair/code` | `{}` → `{"link", "qr", "expires"}`: a one-time pairing link; 429 past six in ten minutes. The owner's own web chat only, and never a browser paired with a code (403) |
| GET | `/api/pair/devices` | `{"devices": [{"id", "label", "created", "seen", "via", "parent", "this"}], "token", "token_file"}`: the browsers paired with a one-time code; `token` says whether browsers may be paired with the token too. The owner's own web chat only |
| POST | `/api/pair/devices/remove` | `{"device"}` → `{"removed": [ids]}`: that browser; 404 for an unknown id; 403 from a browser paired with a code that names another. The owner's own web chat only |
| GET | `/api/push/vapid` | `{"key": "<base64url P-256 point>"}`, the `applicationServerKey`; 404 when push is off |
| POST | `/api/push/subscribe` | the browser's `PushSubscription.toJSON()` → `{"ok": true}` |
| POST | `/api/diag` | `{"entries": [...]}`: what the app saw while it could not connect (storage state, display mode, the error); logged as `web chat diag:` lines, at most 20 per call, never stored → `{"ok": true, "logged": n}` |
| POST | `/api/push/unsubscribe` | `{"endpoint"}` → `{"ok": true, "removed": bool}` |
| POST | `/api/push/seen` | `{"tag", "endpoint"?, "elsewhere"?}`: the app shows that thread in this browser and closed its notifications there. With `endpoint` (this browser's subscription; a browser with notifications off sends none) the bot owes the browser no clear for it; unless `elsewhere` is `false`, the bot also clears the thread on every other browser and drops the push queued for it (Notifications) → `{"ok": true, "owed": bool}` (`owed`: this browser was owed one) |
| POST | `/api/push/unclosed` | `{"endpoint"}`: the app's sweep as it starts or comes back into view; the tags whose notifications no clear reached in this browser (Apple's push service takes none), newest first, which the page closes; the bot drops what it answers → `{"ok": true, "tags": [...]}` |
| GET | `/api/push/subscriptions` | `[{"id", "host", "created_at", "last_seen", "last_ok", "failures"}]`; `id` is a hash of the endpoint, which is never shown |
| POST | `/api/push/revoke` | `{"id"}` → `{"ok": true, "removed": bool}` |
| POST | `/api/relay/pair` | `{}` or `{"via": "relay"}` → `{"link", "qr", "expires", "origin", "bundle", "access"}`: a one-time pairing link for a phone (the relay), on the bot's own origin (409 without `public_url`) or on the relay's copy of the app with the signed bundle's hash (409 without one); `access` is what the phone may do once approved (`"all"` own, `"chat"` relay) |
| POST | `/api/relay/handoff` | `{}` → `{"code": "ABCDE-FGHJK", "expires", "pairing", "open", "access": "chat"}`: a one-time code that sets up a computer at the hosted copy of the app (`docs/webchat-relay.md`, A computer with a code); `open` is the address to type on the computer (the hosted app, with `?relay=<relay url>` unless the hosted copy lists this relay), `expires` in Unix seconds, ten minutes ahead, `pairing` the id the computer's device row carries once it takes the code. 409 with a plain reason when there is no relay, no bundle hash or the handoff is off (`hosted_app` ""); 429 past a relayed phone's two open codes or ten a day; 503 when the relay did not take it. Through the relay, from an approved own-origin phone too, which the owner hears of in the DM |
| GET | `/api/relay/devices` | `[{"id", "name", "paired_at", "origin", "pending", "code"?}]`, the devices paired with the relay; a new one waits with its pairing code. A relay-origin or hosted device also has `cards_allowed` (the owner let it press card buttons), `bundle_verified` (its last check of its app matched) and, when verified, the bot's `release` at that check; one set up with a handoff code has `handoff: true`, `by` (the device that asked for the code, or `"owner"`) and `pairing` (the code's pairing id). Through the relay the asking phone's row has `this_device: true` |
| POST | `/api/relay/approve` | `{"device", "cards"?}` → `{"ok": true}`: let a waiting device in, and set whether a relay-origin or hosted device may press card buttons (`cards`, default false; approving again changes it); 400 for a `cards` that is not true or false, 404 for an unknown device. Through the relay, only for a device whose handoff this same phone started (403 otherwise), with a DM notice to the owner |
| POST | `/api/relay/revoke` | `{"device"}` → `{"ok": true}`: its sessions and streams end, its push subscriptions go; 404 for an unknown device. Through the relay, only a computer the asking phone added with a code (403 otherwise: other devices are removed in the owner's own web chat) |
| GET | `/api/relay/status` | `{"enabled": bool, ...}`: the relay client's state (`connected`, `install_id`, `bot_public`, `client_key`, `sign_public`, `devices`, `pending`, ...), how a phone can pair (`pair_own`, `pair_relay`, and `bundle`, the bundle hash or null), and `handoff` (a code for a computer would work now) with `hosted_app` (where that computer opens the app, "" when off) |
| GET | `/api/settings/{name}` | the page's data; for `routing` (the EA's routing table, `docs/llm-lanes.md` 1.1): `{"local": {"configured", "model", "reachable", "detail"}, "source", "values", "hosted_default", "simple": {"model", "choices": [{"model", "name", "ready"}], "line", "custom", "custom_line"}, "rows": [{"task", "label", "what", "value", "allowed", "locked", "floor", "effective", "why"}]}`; for `notify` (Notifications): `{"briefings": bool, "replies": bool, "rooms": bool, "quiet": "queue" \| "send"}`, the settings in force; for `debug` (Debug mode): `{"on": bool}`; for `home` (Home): `{"briefing", "answers"}`, `answers` `"thread"` or `"home"`; for `week` (This week, only read; Home, This week): `{"lines": [...], "patterns": [...]}`; for `transcripts` (Meeting transcripts, docs/transcripts.md): `{"folders": [{"path", "problem"}], "auto_import": bool, "max"}`; for `opened` (Models, the private threads the owner opened): `{"threads": [{"id", "title", "who", "at"}], "label"}`; 404 for a page the host did not register |
| POST | `/api/settings/{name}` | for `routing`, `{"tasks": {"<task>": "local" \| "hosted" \| "auto"}}`, or the pick at the top alone, `{"hosted_default": "claude" \| "codex"}`, → the page's data with `"saved": true`; the bot writes the owner-private `routing.json`, never `ea-config.json`. 400 with the reason for an unknown task or value or a value under a floor. For `notify`, the keys to change, any of `{"briefings": bool, "replies": bool, "rooms": bool, "quiet": "queue" \| "send"}` → the page's data with `"saved": true`; the bot merges them over the web block's `notify_push` in the owner-private `chat.json` (every other key kept, mode 0600; `preprocessor/web_notify_settings.py`) and pushes by them at once. 400 with the reason for an unknown key, a switch that is not true or false, another `quiet`, an empty body, or a process that is not the owner's. For `debug`, `{"on": bool}` → `{"on": bool, "saved": true}`; the bot writes the chat block's `diagnostics` into the owner-private `chat.json` the same way and sends the health room's row with its `hidden` mark as a `channel` event; 400 "Debug mode takes on or off." for any other body. For `home`, any of `{"tone": "breezy" \| "dry" \| "facts", "push": "gentle" \| "plain" \| "push", "briefing": "home" \| "post", "answers": "thread" \| "home", "evening": "short" \| "whole"}` → the page's data with `"saved": true`, written as the web block's `home` the same way (`"answers": "requests"` from an older copy of the app saves as `"home"`); 400 with the reason for anything else. For `transcripts`, one change, `{"add": "<folder>"}`, `{"remove": "<folder>"}` or `{"auto": bool}` → the page's data with `"saved": true`, applied in the bot's process as the owner's shell would (`transcript_watch.WebSettings`); 400 with the folder check's own sentence ("That is a hidden folder. ...").  Every page: 403 for a relayed request (settings change only in the owner's own web chat) |
| GET | `/api/home?tz=<zone>` | Today as the app draws it (Home): `{"as_of", "stale_after", "date", "heading", "left": [item] (the one list, in its order), "held": [item] (Open, not now), "chats": [{"title", "detail", "state": "needs_you" \| "waiting", "stale", "at", "href", "channel", "thread_key", "project"?}] (Conversations not done), "done": [{"id", "kind", "by": "you" \| "tacitus", "title", "at", "href"?}], "calendar": [{"title", "start", "end", "all_day", "past"}], "reports": [{"kind", "title", "text", "at"}] (where the briefing goes to Home alone), "forecast": {"line", "ask", "want"?} \| null (the forecast line, Weather), "commute": {"show", "title", "under", "lines": [{"n", "line", "state", "left_out", "file", "button"}], "said", "again": {"n", "file", "button"} \| null, "next": {"n", "file", "button", "copied"} \| null, "wait", "copied", "sheet": {"line", "copy", "close"}, "not_today", "started"} \| null}` (the commute card, The commute: a line's `file` is its text in the web store, fetched and copied for the Claude app; null where it does not show, and for a device that may not open its text); an item is `{"id", "ref", "kind": "request" \| "reply" \| "item" \| ..., "label", "title", "detail", "why", "why_kind", "urgency", "due", "fire", "href"? \| "ask"?, "project"?, "after"?, "acts"?}`. Every word is the bot's; the app draws them. `tz` is the device's IANA zone (another is ignored); an older copy's `checkin` and `full` change nothing. Any device that reads may read it, as Action requests; 404 where the bot runs no Home |
| GET | `/api/status` | `{"level": "ok" \| "warn" \| "problem", "line", "conditions": [{"id", "level", "title", "line", "todo", "todo_away"?, "since", "until"?, "action"?, "read"}], "history": [{"key", "id", "level": "ok" \| "warn" \| "problem" \| "info", "title", "line", "since", "until": null \| t, "how": "" \| "fixed" \| "read" \| "event", "changes": [{"at", "what": "back" \| "changed", "level", "title"}], "details"?}], "news", "as_of", "details": bool}`: the status light (Status light); `details` says whether this device may open a condition's details; 404 where the bot runs no light |
| GET | `/api/status/{id}` | `{"id", "detail", "log": [...], "log_from"}`: one condition's technical detail and the log lines of its part, bounded and masked, by a condition's id or a history entry's `key` (a report's or a notice's own text, or a past condition's words, times and log lines) (Status light); 404 for neither; 403 "Details show only in Tacitus on your own network." for a relayed request |
| POST | `/api/status/{id}/read` | `{}` → the summary as `GET /api/status` gives it: the owner read a notice, which ends in the history as read; 404 for an id that is no notice on the light; 403 for a relayed request, as above |
| POST | `/api/status/seen` | `{}` → the summary with `news` 0: the owner opened the sheet, so the light's quiet mark goes on every device (History); any device that reads |
| POST | `/api/relay/attest` | `{"bundle": "<hash>"}`, from a phone through the relay only → `{"ok": true, "bundle_verified": true, "release"}`, or 409 `{"error", "bundle_verified": false}` for another hash; it records the check and grants nothing (Code integrity) |

The owner routes under `/api/relay/`, and `/api/pair`, answer only in
the owner's own web chat (the tailnet, or the bot's machine): a request
the relay client marks with `X-Tacitus-Relay` gets 403, and the client
never forwards them. The exception is four of them, `POST handoff`,
`GET devices`, `POST approve` and `POST revoke`, from an approved phone
paired on the bot's own origin: the client forwards those, in exactly
that spelling, with `X-Tacitus-Relay-Device` set to the session's
device, and the web front end takes them only when that mark names the
device in `X-Tacitus-Relay` and its record is own-origin and approved
(`docs/webchat-relay.md`, What the bot forwards). `/api/relay/attest`
is the other way round: it takes only a request the relay client marks
(400 otherwise). With no relay running, `/api/relay/status` says
`{"enabled": false, "handoff": false, "hosted_app": ""}`, the handoff
409 and the others 404. `card_actions` is false for a request the relay marks
as one that may not confirm a card (`docs/webchat-relay.md`, Where the
app's code comes from).

Channel ids in URLs are URL-encoded, and a thread_key likewise. A route
that names a channel (`/api/channels/{ch}/...`, `/api/cards/{ch}/...`,
`/api/threads/{ch}/...`) takes an old id that `channel_redirects` names
as its new one, so an older link still opens its conversation
(Implementation notes, Redirects).

Errors: JSON `{"error": "..."}` with 400/401/403/404/409/421/429, and
502 when the primary refuses a room change in shadow mode (Rooms). The server
is `http.server.ThreadingHTTPServer` on a daemon thread started by
`start()`, at most 64 connections at once and at most `peer_connections`
(8) from one address other than loopback (one more is closed at once),
and a 30-second socket timeout per connection; `run_forever()` blocks on
a stop event; SSE handlers block on a per-connection `queue.Queue` fed
by the store's event fan-out.

## The owner's own actions

Four things the owner does to messages: search (the Messages rows of
Find or ask), reactions, and editing
or removing their own message. Each is a chat action, as a message is: a
device the relay lets chat may take it, and a device that only reads may
search (a GET). The relay client forwards PATCH and DELETE for that
(`relay_client.METHODS`).

**Search** (`WebStore.search`, `GET /api/search`). The app does not call
this route: Find or ask reads `/api/find`; the route stays for other
readers. With FTS5
(`fts5_available`, a probe on the store's connection when it opens, kept as
`WebStore.search_mode`, which the route answers as `mode`) the query is
split into words of letters and digits, each matched as the start of a
word in any case, with or without accents, every word required
(`"word"*` each, so nothing the owner types is the index's own syntax).
Without it the query is split at spaces and each word must appear
anywhere in the text (LIKE, in any ASCII case, `%` and `_` taken
literally). Both read every channel, archived ones too, unless `channel`
names one, and skip a removed message; the hits come newest first.

**Reactions** (`WebStore.toggle_owner_reaction`). The owner has five:
`+1`, `white_check_mark`, `heart`, `eyes` and `joy`. They live in
`owner_reactions`, never in `reactions`: there the bot's status marks
(`eyes` while it works, `white_check_mark` when done) drive the thread
states, and an owner's check is not the bot's. A toggle leaves
`updated_at` as it is, as a bot reaction does.

**Edit and remove** (`WebStore.owner_edit`, `owner_remove`). Only the
owner's own text message (`kind` `message`), and only in its first 15
minutes (`EDIT_WINDOW_S`), counted from `posted_at`; after that the bot
answers 409 with "You can change a message only in its first 15 minutes."
(or "remove"). An edit keeps the replaced text in `edits`; a removal keeps
the row, marked by `deleted_at`, with its text, its edit history and the
owner's reactions dropped, so nothing of it stays to read. A later write
from elsewhere (`change_message`, a mirror) puts no text, card or file
back on a removed row. Neither dispatches anything: a turn the bot already
started on the message runs on with the words it read (the owner's `stop`
in the thread ends it), and the bot's later turns read the thread as it
is now (`thread_replies`, the rules and the model step).

**Shadow mode.** These stay in the web store. The composite takes the
owner's messages, clicks and room changes (its `inbound` knows no edit,
removal or reaction), `ChatFrontend` has no verb that removes a message,
and a reaction on the
primary would be the bot's, among its status marks. So the primary
keeps the message as it was sent, and the bot's turns there read the
primary's copy: an edit or a removal on the web changes what the web
chat shows.

## Stop a running request

Tap **Cancel** beneath your message while Codex or Claude is working.
The request is marked **Cancelled** when it stops. Drafts and actions
already prepared for review keep their own cards.

## Quick answers

A few messages need no model turn. When the owner's whole message is one
of these phrases (trimmed, in any case, with a trailing `.` or `!`), and
the conversation gives it one target, the bot answers in code at once
(`preprocessor/quick_answers.py`):

| Action | Phrases | When it acts | What it does |
|---|---|---|---|
| Done | done, all done, it's done, that's done, this is done, handled, taken care of, already done, i already did, completed, finished, close it, mark it done, sent, i sent it, submitted, and their few other forms | The conversation's Done button would close or confirm exactly one ledger row, and no card waits in it but a "This looks done" card for that row | The Done button's own write-back: the row closes on his words, with the missed-closure log; one line names the item (a kept item in fixed words) with Not done |
| Cancel | cancel, cancel it, cancel that, cancel this, never mind, nevermind, don't send, do not send | Exactly one card waits for the conversation, a Send, Schedule, Create, Reschedule or Delete card, posted or changed after his previous message | The card's own Cancel handler, with the value stored with the card |
| Send it | send, send it, yes send it, go ahead and send, approve, approved, create it, schedule it, book it, and their few other forms | Exactly one card waits for the conversation | One line that the card waits for his tap, with a link to it. Nothing is pressed: Send and Create stay a tap on the card |
| Try again | try again, retry, again, try that again, try it again | His previous message in the conversation ended in a failure the bot posted (an error, no output, or a turn that never started) in the last 24 hours | One line, then that message runs again through the model turn |

A phrase inside a longer message, a quoted phrase, a question ("done?")
or anything else runs the model turn as before, and so does a phrase in a
conversation with two items, none, two cards or a turn still running. A
`stop` or `cancel` while a turn runs stops the turn first, as before. Each
use is a dispatch-log row on path `quick` (docs/ARCHITECTURE.md, section
8); the thread's next turn reads one line on what the bot did. Not done on
a quick close opens the row again, holds it, and sets the conversation to
Not done as its header button does.

The line the bot posts when a turn fails (an error, no output, or a turn
that never started) carries a Try again button where the failure is recorded
(the web chat alone, whether or not the quick answers are on; not a side
session's or a hand-off's turn, and not in Action requests). One tap runs
the failed message again through the normal path, as a reply in the
conversation, and the button gives way to the line and "Trying your
message again." (`_failed_line`, `_retry_button`, `handle_retry_turn` in
`ea-chat-bot.py`). The line is a note with `undo` set: it waits on
nobody, its own push stands, and no quick answer counts it as a card. The
tap and a typed "try again" read one record and take it
(`Failures.take`), so the message runs again once between them.

One quick answer runs at a time in a conversation: a second message waits
for the first's answer, and the same words again within two seconds of an
answer (a message sent twice) get no second answer and no model turn
(`quick_answers.Gate`, a dispatch-log row `quick-repeat`).

The switch "Answer done, cancel and try again at once" in the Settings
menu turns them off and on (`/api/settings/quick`,
`web_notify_settings.QuickSettings`): it writes the web block's
`quick_answers` in the owner-private `chat.json`, which the bot reads on
each message. The bot serves the page only where the web chat runs alone,
and only the owner's own copy of the app shows the row.

## Muted channels

A new message in a muted channel shows no dot on its row in the Projects
menu, nor on the top row's control. A
conversation there the owner worked in is in Recent like any other. Its
threads count as they always do, and pushes are unchanged (Notifications): a reply in a
conversation the owner wrote in still pushes. The flag is the store's
(`channels.muted`) and this app's alone; shadow mode does not tell the
primary.

- A new digest channel starts muted (`MUTED_KINDS`), and a store from
  before the column mutes its digest channels.
- The health channel (the web block's `notify.health`) is muted once per
  store when the bot starts (`WebFrontend._mute_defaults`,
  `WebStore.mute_once`, the meta key `muted_default:<id>`); an unmute
  after that stays through restarts. The EA channel named as the health
  channel is never muted.
- The owner mutes and unmutes a room from its menu (Rename room, Mute or
  Unmute, Archive room) and the digests from theirs (Mute or Unmute
  alone); `POST /api/channels/{ch}/mute` or `/unmute`. The EA channel and
  the DM refuse.

## Debug mode

Most installs do not want the bot's own checks and reports in their
chat. Debug mode, off by default, decides whether they post at all. It
is the chat block's `diagnostics` (`ea_config.diagnostics_on`: only a
literal `true` turns it on). An owner process reads it from the
owner-private `chat.json` alone, so the resident's copy in
`ea-config.json` never turns it on or off for the owner's posts.

- **Where the owner sets it.** The Settings menu has a Debug mode switch
  ("Shows the checks and reports Tacitus runs on itself. Problems you need
  to fix show either way."), in the owner's own copy of the app, where
  `/api/me` names the `debug` page. It reads the bot's answer each time
  the menu opens and saves at once. From a shell, and on Slack:
  `python3 preprocessor/chat_notify.py debug on` (or `off`; with no word
  it says which).
- **The gate.** A poster marks one of the bot's own reports
  `diagnostic=True` (`chat_notify.post`, `post_digest`,
  `chat_alerts.post_to_chat`, `chat_notify.py post --diagnostic`).
  With debug mode off such a post goes to no front end, Slack or web, and
  to no quiet-hours queue; a diagnostic held overnight while debug mode
  was on is dropped by a flush after it went off. The call prints one line
  to the poster's log (`[debug mode off] diagnostic for '<key>' not
  posted`, with its length and no word of its text) and returns True, so
  the poster's cursor, window or snapshot moves on as after a post: turning
  debug mode on later brings no backlog. The work behind each report still
  runs and keeps its own record (its log, its state file, its run record).
  A poster whose report is the only use of its work asks first
  (`chat_notify.diagnostic_muted`) and builds nothing while debug mode is
  off, with one log line: the mail digest (its window still moves on),
  the nightly invite eval and the remote model's weekly report. A fault
  the owner must see does not wait on debug mode: the nightly eval's
  verdict also goes to the record of scheduled runs, and three runs in a
  row with a failed case show on the status light (Status light); so does
  the weekly release tests' verdict, after one red or amber run.
- **The health room is no project.** `/api/channels` marks the health
  room (the web block's `notify.health`, when it is a room: never the EA
  channel, the DM, Scheduling or the digests) `diagnostic` in any mode,
  and the app never lists it among the conversations: not a row of the
  Projects menu, not a row of Everything, not a place in Find, and not
  in Recent. `/api/everything`, `/api/recent` and `/api/find` leave its
  threads out on the bot's side too. Debug mode means the owner can open
  it: with debug mode on the status sheet offers Open the health room,
  which opens its list; with it off the room is also `hidden`, and the
  sheet offers nothing. Its threads stay in the store. A save sends the
  room's row with `hidden` as a `channel` event, so every open app takes
  the offer away or brings it back at once. The Mail digests channel
  stays: it holds the list and admissions digests as well.
- **Alerts.** A post with no mark goes out in any mode. On the web chat
  an alert or report the status light can carry (`light=`, Status light)
  goes to the light in either mode, and in debug mode the health room
  gets it as well, as it was written: the room is the log. A diagnostic
  report goes to that room alone where it has one: on the light it was a
  second copy beside the warnings. While the
  health room is hidden, a post under the `health` key that names no kind
  is a notice to read on the light (GENERIC_NOTICE's words), never a post
  in Ask Tacitus; only while the light is not running does it go to the
  EA channel (`chat_notify._web_route`). On Slack the health webhook keeps
  its alerts.
- **An install from before the switch** has no `diagnostics` key, so it
  reads off: its diagnostics stop with the update, and its health room
  leaves the Projects menu with its history kept. Turning debug mode on shows the
  room and its history again.
- **`EA_DEBUG`** does not turn debug mode on. It sets the log level of one
  process (ea-config.json `log_level`), often for a short time while
  chasing a problem, and the resident can set it in `~/.ea/.env`; what the
  user sees in the chat is their own choice in Settings.

Each poster's kind (`tests/test_debug_mode.py` holds this table, and fails
when a new poster under the `health` key or a digest is not in it):

| Post | Poster | Kind |
|---|---|---|
| The mail the gate held back ("Mail your own model held back ...") | `mail_gate.py digest` | diagnostic |
| A briefing preview | `remote_briefing.py run --dry-run --preview` | diagnostic |
| The remote model's report, and the line on the shadow run's last day | `mail_privacy.py report --post` | diagnostic |
| The remote model's numbers past a limit (the share of mail whose extraction failed, the minutes the own model's reloads cost on the last whole day: `mail_privacy.breaches`) | `mail_privacy.py report --post` | alert |
| The invite eval | `invite_eval.py --post` | diagnostic |
| The nightly reconcile's summary | `ledger_reconcile.py run` | diagnostic |
| A closure signal that now closes or proposes | `closure_policy.py` | diagnostic |
| A watched closure signal (a reply given in another thread) that now closes without a card, or asks again | `closure_policy.py update` | alert, in the EA channel |
| Full-mode and remote briefing evals that failed, flaked (a case that failed once and passed when run again) or could not run (a usage limit, a harness failure); a confirmed failure also shows on the status light | `tests/evals/run_full_if_changed.sh` | diagnostic |
| Release tests that are not green, or that a usage limit stopped | `tests/release/run_release.py --alert` | diagnostic |
| The outbound web review: its all-clear, and a first run's missing cursor alone | `scripts/outbound-review.py` | diagnostic |
| The outbound web review with requests to look at (a blocked fetch, an encoded or long address, a volume spike, a new host's volume) | `scripts/outbound-review.py` | alert |
| The outbound web review when a protection did not hold (a web tool in a cron lane, an ea-bot log rewritten, a cursor refused) | `scripts/outbound-review.py` | alert |
| The sentinel: a service down, a briefing that did not post, a Graph breaker open 30 minutes, a sign-in that cannot renew, the mail mediator down, and its recovery | `sentinel.py check` | alert |
| The boundary audit, on a change | `scripts/boundary-audit.py` | alert |
| A plugin whose files changed, which does not act | `plugin_registry.alert_integrity_failures` | alert |
| Sealed mail that fails to seal or comes back unread in bulk | `ghost_week.tripwire` | alert |
| A change in the ea-bot stores that steer later sessions | `scripts/persistence-digest.py` | alert |
| An instruction file that a Codex run left in a folder it writes | `instruction_files.py` | alert |
| A standing rule added or retired, or a setting he or the assistant changed (a setting the learner moved, such as a commute weight, goes to the script's log) | `scripts/preferences-digest.py` | alert |
| The list digests and the admissions digest | `remote_digests.py` | content |

A loud alert (`alert.py`, a page watch), a card, the briefings and a
failed update (the briefing's update line) never pass through the gate.

## Agent and model details

A reply in a conversation ends with a line that says which part of
Tacitus wrote it, on which model, how long it took and how much of the
plan it used (`---`, then `EA · opus: 11s · 10% session ...`, maybe a
rate-limit warning under it: `claude_usage.format_usage_footer`). The
plan is that of the provider that ran the turn (`turn_usage.py`):
Claude's for `opus` and `fable`, Codex's for `codex`, none for `local`,
which shows its time alone. A
reply that used the scheduling tools also ends with their trace (`─────`,
then one `:calendar: propose-meeting (...) → 3 options /1.7s` line per
call: `_format_scheduler_trace`). Most owners do not need them on every
reply, so the web chat leaves them out unless the owner asks.

- **Where the owner sets it.** The Settings menu has a "Show agent and
  model details" switch, off by default, in the owner's own copy of the
  app, where `/api/me` names the `details` page. It is the web block's
  `show_details` in the owner-private `chat.json` (only a literal `true`
  turns it on), saved at once
  (`web_notify_settings.DetailsSettings`). Every copy of the app reads it
  when it starts, before it draws a conversation, and when the menu
  opens; a device away from home reads it and cannot change it.
- **The cut.** The text stays in the store as the bot wrote it. The web
  front end marks where the details begin (`details_at`, in the app's
  string index, on each bot reply that ends with them:
  `web_frontend.details_at`), and the app shows the reply up to there
  while the switch is off. A trace posted on its own (one that did not fit
  in the reply) is all details, so it does not show. Copy, search and
  Slack are unchanged.
- **A bot without the page** (an older bot, or a host that does not
  register it) leaves every reply whole.

## Status light

A light in the app's top bar answers one question: is everything working
right now. It is a quiet grey ring with a check while it is, a triangle
in the ink when something is degraded or will fix itself, a red disc when
something needs the owner (One orange), and never a debug
surface: plain words first, the technical detail only when the owner
opens it. It replaces the alerts that told of a state in Ask Tacitus.

```mermaid
flowchart LR
    subgraph ownerrec["Owner records, read through the owner checks"]
        sentinel["The sentinel's results, every 10 minutes"]
        audit["The boundary audit's state, daily"]
        upd["The updater's status"]
        runs["The record of scheduled runs"]
        pdfrec["The PDF reads' level"]
        notices["Notices: the outbound review, the persistence watch,<br/>the preference digest, the sealed-mail tripwire"]
    end
    subgraph resrec["From the resident's space: fixed words only"]
        breakers["Circuit breakers"]
        profile["user-profile.json"]
    end
    own["The bot's own readings: the Tailscale sign-in,<br/>the relay client, the plugins, the local model"]
    tick["A tick every 30 seconds:<br/>the conditions now, each warn or problem"]
    ownerrec --> tick
    resrec --> tick
    own --> tick
    tick --> grace{"Past its grace, where it has one?<br/>the local model: as long as its loads last here, 10 to 20 minutes"}
    grace -->|yes| light["The light: a grey check, a triangle for warn, a red disc for problem;<br/>a push for the conditions that push"]
    grace -->|"not yet"| quiet["Not shown yet"]
    light --> app["The web app's top bar;<br/>the plain words, what to do, the detail on a tap"]
    notices -.->|"stay until you mark each one read"| light
```

*Figure 1. Where the status light's conditions come from and what
raises it. The bot reads what the system already records, every 30
seconds, with no probe of its own. An owner record counts only after
the owner checks; what comes from the resident's space adds a condition
in fixed words, never its text. A condition with a grace, such as the
local model's reload, waits that long before it shows. A security notice
stays on the light until you read it. The table below lists every
condition, its source and its level.*

**The bot's side** (`preprocessor/status_light.py`, the bot's
`WebFrontend.light`). A tick every 30 seconds (`LIGHT_TICK_S`) reads the
state the system already keeps, with no probe of its own, and gives the
conditions now: each with an id, a level (`warn` or `problem`), a title
of a few words, one plain sentence, what the owner can do, since when,
an action the app can offer where one exists, and a technical detail with
the log lines of its part for the drill-down. The overall level is the
worst condition's, `ok` with none; the line is "All good", the one
condition's title, or "N things need a look". The red disc means the owner must
act; what fixes itself or asks nothing of the owner is the triangle. What to
do is complete without the details: a step only someone at Tacitus's
computer can take says so in plain words and ends "If someone set
Tacitus up for you, ask them.", and the details hold the commands for
that person. Where the app can start the step (Connect starts the Drive
sign-in; Sign in again asks for the Outlook, Codex or Claude sign-in card),
the condition carries that button instead.

The Models page opens with "Sign-in": each AI that is set up here, which
one does the work, and whether it is signed in
(`/api/settings/signin`). A Codex or a Claude that is signed out has Sign
in again, which says `connect Codex` or `connect Claude`; where the card
cannot work, the row has the command for the computer. Claude's row warns
from seven days before its sign-in ends, and says that Codex can do the work
where it is set up too. Antigravity's row has what its last run said:
signed in, signed out with the command, or not known yet. An
AI that is not set up is not in the list. An open Models page reads the
list again when the status light changes. The sign-in card's link and
code are not in the stored card: the app reads them from
`/api/settings/signin-live` while they work and draws them, on the card
whose sign-in runs and on no other, with a Copy button (`signinPart` in `app.js`; docs/security-model.md, "AI
sign-in from the chat"). For Claude the card has the link and a field for the
code that Anthropic's page gives. The app sends it by a `POST` to the same
address with the card and the question that it answers, and keeps nothing of
it, so the card shows the same field after the phone loads the app again. This page both reads and
acts (`acts` on the page's object): it answers only a request that may press
a card's buttons.

| Condition | Source | Level |
|---|---|---|
| Tacitus stopped (the bot's service, or its container); no briefing today | the sentinel's `results.json`, every 10 minutes | problem |
| Scheduled work stopped (the cron heartbeat) | the sentinel | problem, pushes |
| Claude sign-in needs you; Codex sign-in needs you | the sentinel, for each model in use here (model_routing.watched); ea-bot's own sign-in, and yours for the one that sorts the mail (codex_login.py, claude_login.py) | problem, pushes. Each carries Sign in again, which says `connect Codex` or `connect Claude` (preprocessor/hosted_signin.py), except where the card cannot work, and it clears at once when the new login is in place; warn while it stops nothing: Claude, itself signed in, does the work of a Codex that is signed out, or no task and no scheduled plugin needs Claude and Codex is signed in |
| Mail sign-in needs you (the ledger sync's last run found no Outlook token); Mail helper stopped (the mediator's unit, where mail mediation is on) | the sentinel | problem, pushes. Mail sign-in needs you carries Sign in again, which says `connect Outlook` (preprocessor/outlook_signin.py), except where the Graph gate holds the sign-in with its sign-in from the chat off (the default); it clears once a chat sign-in saved, before the sentinel's next run |
| Program files unprotected (the deploy tree's check) | the sentinel | problem, pushes |
| Work held: the pause cannot be read, so no scheduled run starts and chat answers nothing | the pause as a scheduled run reads it (`ea_config.scheduled_pause`), on each tick | problem, pushes |
| Mail and calendar are not read: the owner's record of which ones to read (`~/.ea-private/accounts.json`) is there and cannot be read | that record (`accounts.owner_choice`), on each tick | problem, pushes |
| Your privacy settings need a repair: the rules, the keep list, an entry of them or the mail gate's settings cannot be read, so mail is held back, and with the mail gate on every Teams chat too; or the owner's own model cannot be used and the mail his keep list names is held back (docs/remote-llm.md, "When the rules cannot be read"); nothing while no mail is held back | those two files (`privacy_rules.notice`), on each tick; the sentinel's `privacy_readable` check adds no second one | problem, pushes |
| Start at boot is off; a second copy runs; no afternoon update; no weekly review; a scheduled job failed (a briefing, the weekly review, or a calendar protection write); held messages stuck; running an older copy; a check the sentinel adds later | the sentinel | warn |
| Checks stopped (the sentinel's results are over 40 minutes old; not while Tacitus is paused, nor in the first minutes after the computer starts) | the sentinel's `results.json` | warn |
| Outlook is not answering, or is limiting Tacitus | `circuit-breakers.json`, the Graph lanes | warn, however long (Microsoft's outage asks nothing of the owner) |
| A service is not answering | `circuit-breakers.json`, another service | warn |
| A safety check failed / needs a look | the boundary audit's state (daily) | problem (a FAIL), pushes; warn (WARN only) |
| The mail gate needs its update | the same state, when its one finding is a gate of another version than the installed one | warn; the card gives the command |
| An add-on is switched off | the bot's own check of each plugin (`plugin_registry.verified_plugins`); the record of posted failures where that check cannot run | problem |
| Private mail check failed (the sealed-mail tripwire) | a notice | problem, pushes, until read |
| A web safety check failed (an outbound review where a protection did not hold) | a notice | problem, pushes, until read |
| A setting changed (the persistence watch) | a notice | warn, until read |
| Your rules changed (a standing rule added or retired, or a setting he or the assistant changed: the preference digest) | a notice | warn, until read |
| Claude plan limit reached / Claude plan nearly used (90%) | the saved rate-limit reading of the Claude plan (`rate_limits.py`), when under 12 hours old and its window has not reset | problem, pushes / warn |
| Your own AI model is not answering | `model_routing.local_status`: a failure after the grace (`remote_llm.load_grace_s`: as long as loads on this install have lasted over the last two weeks, 10 to 20 minutes); never while its server loads it; loading answers past the grace show at once, the detail naming what the server answered | warn, with Open Models |
| Away from home is down (the relay client not connected) | the relay client, after 10 minutes | warn |
| An update did not install, stopped, waits for a new key, is on hold, or was not looked for in two days | the updater's status (`update_status.doctor_row`), on the release layout | warn, with Show version |
| Google Drive is not connected | the Drive accounts user-profile.json lists with no sign-in | warn, with Connect |
| Briefing not checked (the pre-send review failed on three days in a row, with no good check on those days) | `briefing-review-state.json` in the remote-LLM store (docs/llm-lanes.md, "The pre-send review") | warn |
| A scheduled job keeps failing (a mode run-agent.sh runs, or a job that records itself, failed three times in a row; one clean run clears it) | the record of scheduled runs (`scheduled-runs.json`, `preprocessor/scheduled_runs.py`) | problem for a job that leaves the owner without his day's work (the briefing, the checks for urgent mail, new mail and meeting requests, a job not named); warn for the afternoon update, the weekly review, the digests, and for any job whose last error is a service that does not answer |
| Nightly self-test failed (one run of `tests/evals/run_full_if_changed.sh` with a confirmed failure: a case that failed and failed again when run the same night, or failed on two runs in a row; the line names the case. A case that failed once and passed when run again is a flake: a clean run, never on the light; a usage limit or a harness failure records nothing) | the record of scheduled runs, job `nightly-eval` (`tests/evals/nightly.py`) | warn (the maintainer's; it shows only where `eval_full_enabled` in the owner's `evals.json` lets it run) |
| Weekly release tests failed (one red or amber run of `tests/release/run_weekly.sh`, with its first reason; a green run clears it; a harness failure, a run a usage limit stopped or a skipped run records nothing) | the record of scheduled runs, job `release-tests` | warn (the maintainer's; it shows only where `release_tests_enabled` in the owner's `evals.json` lets the tests run) |
| A calendar cannot be read (the owner's last calendar read, before it works out free time, could not read a Google account's calendar, or the bot's lookup of meetings with an item's people did not read a calendar twice in a row, an Outlook one only where the calendar is Outlook; the calendars on a Mac are a condition of their own, since no meeting time is offered without them; one condition for every such calendar, naming only their kind; the next good read of an account clears it) | the record of calendars that could not be read (`calendar-reads.json`, `preprocessor/calendar_reads.py`), written by the preprocess and by the bot's lookup (`preprocessor/calendar_people.py`) | warn; what to do follows the reason: sign in again for a sign-in that is gone (Connect for a Google calendar, Sign in again for an Outlook one; on the computer where the Graph gate holds Outlook's and its sign-in from the chat is off), nothing for a service that did not answer. Each scheduling answer still says so in its own reply |
| Working hours are not set (the owner's last read of the EA-Managed calendar found no `wh` event in the days it reads ahead, so no scheduling answer has times; a read that finds one clears it, a read of that calendar that fails leaves it as it was, and an install with no EA-Managed calendar never shows it) | the same record (`no_working_hours`) | warn, no push; what to do: add a repeating `wh Working Hours` event to the EA-Managed calendar (docs/SCHEDULING.md, Change working hours). Each scheduling answer still says availability cannot be computed |
| No calendar for working hours (the scheduling preferences name no EA-Managed calendar, so no scheduling answer has times; shown only on a mode that creates events, assistant and collaborator, whose mode is the only field read from `ea-config.json`; a reviewer install, where the calendar is optional, shows nothing; a read that finds the calendar set up clears it) | the same record (`no_ea_calendar`) | warn, no push, no chat post; what to do: create the EA-Managed calendar and record its id (docs/SETUP.md, The EA-Managed calendar). Each scheduling answer still says availability cannot be computed |
| PDFs read with less protection (the owner's last read of a sender's PDF used the separated fallback: this computer has no sandbox for it, so pdftotext read it in a separate, limited process); PDFs in mail are not read (no sandbox and no pdftotext, so the text of each PDF was skipped and its record says so); a read in the sandbox clears either (docs/security-model.md, Mail attachments) | the record of the level the reads used (`pdf-reader.json`, `preprocessor/pdf_child.py`), written by the owner's PDF reads | warn, no push; the details name the level, what held and the fix (a Linux kernel with Landlock and seccomp, sandbox-exec on macOS, or poppler-utils), and `python3 preprocessor/pdf_child.py --check` |
| The Tailscale sign-in uses the weaker way (header sign-in over loopback TCP); Phones sign in with the code only (the sign-in is off for this Tailscale, or over TCP and tailscale serve does not reach the Unix socket) | the running web chat's own reading of its sign-in (`tailnet_source.posture`); the detail names the `tailscale serve` command for the Unix socket and the root step (Identity and auth) | warn |
| A check could not run | a source that failed (its kind of error only) | warn |

Never on the light: the crontab against `crontab.master` (the symptom
checks see what it breaks), the resident pane (chat turns do not run
there), a tuning or tool model's own breaker, an update channel set in
the wrong file or a tree not laid out for updates (the doctor says
those). The doctor's own checks are not read: the doctor keeps no result
between runs, and the light never runs it.

**Trust.** The status comes from the owner's bot. An owner file it reads
(the sentinel's results, the audit's state, the plugin record, the
updater's status, the plan reading, the record of scheduled runs, the
record of calendars that could not be read, the record of the PDF
reads' level) passes the owner checks. What comes
from the resident's space (the breakers, user-profile.json) adds a
condition in the fixed words above, with only checked fields (a known
service, a count, a time, a fixed kind of error) in its detail, never its
text. A notice's text is the poster's own report, shown escaped in the
drill-down.

**Memory and the history.** The store keeps what the light showed
(`light_memory`): when each condition began (the source's own time where
it has one), and the history. A condition with a grace (the local model,
the relay) shows once it has lasted that long.

**History.** The light keeps two weeks (`HISTORY_KEEP_S`), at most 200
entries (`HISTORY_MAX`, the open ones always kept), newest first:

- *One entry per condition*: its start, each change of its level or
  words (the last ten, `CHANGES_MAX`), and its end: `fixed` when it
  cleared, `read` when the owner marked a notice seen. While it lasts,
  the sheet says since when and "Still so after 3 hours", so a sentinel
  alert that stays the same is one entry whose line grows, not an alert
  every few hours; the recovery ends it.
- *A flap is one entry.* A condition back within 30 minutes of its end
  (`REOPEN_S`) continues its entry with a change that says it came back,
  with the time it had cleared (`cleared`). The sheet says the entry as
  one sequence: "Since 6:30 AM. It cleared at 7:18 AM and came back at
  7:31 AM. Still so after 3 hours."; three returns or more say how many
  and the last; a record with no `cleared` says the return alone ("It
  cleared and came back at 7:18 AM.").
- *A report is an entry* that starts and ends at its time (`how`
  `event`): what a poster names with an event kind (Alerts that the light
  carries, below) and a scheduled run's status line, its words fixed by
  its kind (`status_light.EVENT_WORDS`, `info` for one that tells, `warn`
  for a failure) and its text in the store (`light_notices`, kind
  `event:<kind>`, read as it comes), shown only as its Details.
- *The sentinel's own recoveries* (two days in `results.json`) are added
  when no entry covers them, so a light that was red while the bot
  itself was down still explains itself.
- *The quiet mark.* `news` counts the entries that ended since the owner
  last opened the sheet (the store's `light_opened` mark), save notices he
  read himself: what came and went while he was away. The app puts a
  small dot in the ink on the light (never a badge, whose number is what waits) and
  says "N new in the history" in its label; opening the sheet sends
  `POST /api/status/seen` and the mark goes on every device.
- A memory from before the history keeps its day of cleared rows as
  ended entries.

**The `light` event.** When the level or a condition changes (its id,
level or words), an entry starts, changes or ends, or `news` changes, the
tick sends the summary as a `light` event, and every open app redraws the
light and an open sheet.

**Notifications.** A condition marked to push sends one notification
when it turns red: "Tacitus" and its sentence (or "N things need a
look."), under the tag `status`, at high urgency, opening `#/status`
(the sheet). It pushes once per episode, and not again for six hours
(`PUSH_AGAIN_S`) if it comes back. Once every condition that pushed has
cleared, the notification is cleared on each device it reached, with no
new buzz; opening the sheet clears it everywhere too (`/api/push/seen`
with the tag `status`). Only where the web chat runs alone: in shadow
mode the primary's health channel has the alert.

**The drill-down.** `GET /api/status/{id}` gives a condition's detail
and the log lines of its part, only in the owner's own web chat: a
relayed request gets 403 with "Details show only in Tacitus on your own
network.", the rule a settings change follows, and the sheet says that
line instead of Details. The lines come only from owner logs that hold
no mail, and only lines of a known shape: the sentinel's (`sentinel.log`,
that check's own lines), the Graph client's retries (`graph-client.log`,
"Graph API HTTP 5xx ..." lines), the mediator's audit
(`mail-mediator.log`, a failed run's time, tool, verb and outcome), the
boundary audit's last table (its warn and FAIL rows), the updater's
`[update]` lines, and the local model's failed calls (time, task and the
kind of error). The ledger sync's log, the tagger's and the bot's own
are never read: they can name mail. At most the newest 20 lines from an
hour before the condition began, each cut at 300 characters, 6,000 in
all; the detail at 4,000. Every line and the detail pass
`log_redact.redact`: the credential shapes the secrets lint refuses, a
bearer value, the value after a secret-looking name, then the doctor's
`--share` masking (addresses, home-path names, URLs, hosts, long ids).

**Alerts that the light carries** (`chat_notify.post(..., light=<kind>)`,
on the web chat in either mode, while the bot's light ticked in the last
five minutes; otherwise, and on any failure, the alert posts as before).
No system alert or report is a post in a conversation: what goes to Ask
Tacitus is what answers something the owner asked, and the questions only
he can answer (the housekeeping's).

| Alert | Poster | Now |
|---|---|---|
| The sentinel's problems and its recovery | `sentinel.py check` | light, one history entry per check from its start to its recovery; a push once for the conditions marked so above |
| An open breaker (through the sentinel) | `sentinel.py check` | the breakers' own condition (Outlook, another service; the owner's own model on its own line); the sentinel's fingerprint keys an open breaker on its services alone, so one outage is one alert |
| The boundary audit, on a change | `scripts/boundary-audit.py` | light (its state); a push once on a FAIL |
| A plugin whose files changed | `plugin_registry.alert_integrity_failures` | light |
| The sealed-mail tripwire | `ghost_week.tripwire` | must read: red, a push once, Got it |
| An outbound review where a protection did not hold | `scripts/outbound-review.py` | must read: red, a push once, Got it |
| An outbound review with requests to look at | `scripts/outbound-review.py` | must read: a warning ("Web requests to check"), Got it; no push |
| The persistence watch; an instruction file that a Codex run left | `scripts/persistence-digest.py`, `instruction_files.py` | must read: a warning, Got it; no push |
| A standing rule added or retired, or a setting he or the assistant changed | `scripts/preferences-digest.py` | must read: a warning ("Your rules changed"), Got it; no push; a setting the learner moved is a line in the script's log |
| Full-mode and remote briefing evals that failed, flaked or could not run | `tests/evals/run_full_if_changed.sh` | a diagnostic (below): "Self-test report", "Self-test case missed once" or "A self-test could not run" (a usage limit, informational); a confirmed failure is a warning condition where the eval switch is on |
| Release tests that are not green, or that a usage limit stopped | `tests/release/run_release.py --alert` | a diagnostic (below); a run a usage limit stopped is "A self-test could not run", informational |
| The nightly reconcile's summary | `ledger_reconcile.py run` | a diagnostic (below) |
| A closure signal that now closes or proposes | `closure_policy.py` | a diagnostic (below) |
| The remote model's report | `mail_privacy.py report --post` | a diagnostic (below) |
| The remote model's numbers past a limit | `mail_privacy.py report --post` | a history entry ("Your own AI needs a look"), a warning, in either mode |
| The invite eval | `invite_eval.py --post` | a diagnostic (below) |
| The night's housekeeping | `row_housekeeping.py` | a history entry ("Old items tidied") with the list in its Details; only its questions, which want his words, post in Ask Tacitus |
| The daily tidy of old scratch files | `state_tidy.py` (the persistence digest's tick) | a history entry ("Old scratch files") with the counts in its Details, at most once a week and only when something can go or went |
| A scheduled run that posted a status line in place of its work | `run-agent.sh`, `run-plugin.sh` (`notice="run:<job>"`) | a history entry ("A scheduled job did not run"); Home carries a briefing's, as before; three in a row are a condition |

The must-read kinds are the security alerts of docs/security-model.md (Owner
trust): `tripwire`, `outbound`, `outbound-check`, `persistence` and
`preferences` (`chat_notify.LIGHT_NOTICE_KINDS`). Each stays on the light,
on top of its level, until the owner taps Got it, and ends in the history
as read; the tripwire and a protection that did not hold are red and push.

**A notice with a check behind it.** A notice that asks for a step is
done with when the check behind that step passes: the light marks it
read at its next look, and it ends in the history as cleared, not as
read. `status_light.NOTICE_CHECKS` is the one table of those kinds. It
holds `signin-grace`, which clears once the sign-in's posture
(`tailnet_source.current_posture`) judged the sign-in and is no longer
the grace; the `signin` condition goes on showing the posture as it
stands. A posture says whether it judged the sign-in
(`tailnet_source.Posture`, `judged`): one that could not read the
Tailscale daemon judged nothing, an answer with no such mark counts as
not judged, and a check that cannot answer leaves the notice. A notice whose
check passes at the first look that sees it still gets its entry in the
history. Every other kind has no check behind it, since
reading it is the point, and waits for Got it. The boundary audit's
condition is no notice: it follows the audit's state file, so it clears
at the audit's next clean run (the card says that it goes away by
itself), daily or at once after
`python3 scripts/boundary-audit.py` on the computer (its Details say so).

**Away from home.** A relayed session may not mark a notice read (the
drill-down's rule, below) or change a setting, so the app draws there
neither Got it nor a button that opens a settings page (Open Models). A
condition whose words name one of the two carries a second form,
`todo_away`: each sentence that names Got it gives way to "To clear this,
open Tacitus on your own network.", and each that names the settings
button to "To change this, open Tacitus on your own network."
(`status_light.away_todo`; a condition may give its own words). The app
shows that form wherever the summary's `details` is false, which is where
it draws neither button. A button that sends a chat message (Connect) is
drawn everywhere. So a card never names Got it or a settings button that
is not on the screen.
A report (`chat_notify.LIGHT_EVENT_KINDS`) asks nothing: it is an entry in
the history. In debug mode the health room also gets each one as written,
the log. A diagnostic report posts only in debug mode, and goes to the
health room alone where the health key names a room of its own: in the
history it was a second copy beside the warnings, and a fault it reports
has a condition of its own (the record of scheduled runs). With no such
room it is a history entry, as before, so no report is lost. On Slack
nothing changes: there is no light, and the health webhook keeps every
alert.

**The app.** The light sits in the top row, between Find or ask and
Settings, at every width. Each
level has a shape as well as a colour (a ringed check, calm and a little
faded; a triangle with a mark; a filled circle with a mark) and its
words in the label ("Status: All good"). It carries the connection as
well, so the live dot leaves the top bar while the light shows (it stays
where the bot runs no light): the light pulses while the stream opens
again, its label and tooltip saying "Reconnecting ...", and once the
stream has been down past the dot's grace it is a dashed ring that says
it cannot know, with the Settings line's words ("Not connected since
... Trying again ...") in its tooltip and at the top of the sheet. Under a mouse, or with the
keyboard's focus, a tooltip says the line and the conditions. A press
(a tap on a phone) opens the sheet, "How Tacitus is doing", docked to the
bottom on a phone: the line and when it was checked, then a block per
condition with its edge in the level's colour (grey, the ink for a warning,
red for a problem), its sentence, since when,
what to do, its action (Connect posts its words in a new Ask Tacitus
conversation, Open Models opens Settings), Got it on a notice, and
Details folded, which reads the drill-down when opened and has Copy; then
the history (History, above: each entry's title, since when and still
so, or its times, how long and how it ended, a report's line, its last
three changes, Details on the owner's own network), and in debug mode Open
the health room. The app asks for
the status when it starts (where `/api/me` says `light`) and each time
its stream opens, and redraws on each `light` event; a Details left open
stays open through a redraw. `#/status` opens the sheet over the place
the app shows. The welcome's third card says the light stays grey while
everything works.

## Home

Today (the Home pane) is one ranked list of everything that waits on the
owner, and nothing on it decides for him. The order is the product: each
row says the plain reason it sits where it does, so the order explains
itself. Every word on it is built in code from the state the system keeps;
no model writes anything on Today. The owner's words that set it: "The
Home Screen should be dramatically simplified and not make decisions for
me, rather just prioritize order."

**The bot's side** (`preprocessor/home_screen.py`, the bot's
`WebFrontend.home`; `build`). Today is built from, read-only:

| Part | Source |
|---|---|
| The one list (`left`) | everything that waits on him, in one order (`_left_all`): the Action requests that wait for a tap (`WebFrontend.requests`, never one at work), the close proposals ("Looks done?", with Done and Not done), the briefing's ranked `today_top` still open (less what the post leaves out upstream: `ledger.waiting_off_list`, a row merged into another, a thread the owner said gets no reply; never the post's own list after its pre-send review, so the same ledger gives the same list on any day), the replies owed a day or more (`ledger.reply_backlog` from the Replies ladder's first rung, `REPLY_DRAFT_DAYS`), the work cases (Letters and other work, below), the conversations that wait on him, a room for a new project. A row or thread is listed once. The order is the ranking: a conversation quiet for a week last, then by urgency (overdue, soon, calm), then by kind (a tap, a question, a reply, a task, a conversation), then by date; within that, the order each source gave (the briefing's own ranking, the ladder's oldest first). What is still open with no change since he saw it (Still open, below) is the tail of the same list, in the same order. At most `home.left_max` (100) rows: the cap bounds a runaway, the app folds the rest |
| Each row's reason (`why`, `why_kind`) | the first cause of the ranking that holds for it, in one short phrase (`reason`): "Overdue 2 days", "Due today", "Due Friday" (a card's own "Starts today", "Expires tomorrow"), "A card waits for your tap", "Looks done? Yes or no", "Waits on your answer", "Waits on your answer in chat", "A new project with no room", "Waiting 6 days" for a reply ("From someone on your list, waiting 6 days" when its sender is on the VIP list, `config/vip_senders.txt`), an item of the briefing's ranking ("On today's briefing"), "No change since you saw it" (the tail), "Quiet for a week". A row a send moved on says that instead ("Sent 11:34. Still open: due Friday.", `after`) |
| The count line (`heading`) | one line in code (`heading`): "7 things. 2 due today, 1 overdue.", "Nothing waits for you." |
| Open, not now (`held`) | the rows he set aside himself with Not done (`on_hold`); they stay off the list until their hold ends (Open, not now, below). His Later keeps a row away until its day (`ledger.PARKED`). Nothing else is held back: not by the hour, a trip, a vacation or the calendar |
| Letters and other work | one item per work case, kind `letter` for a letter and kind `case` (`case:<id>`, choices `case:*`, `Hooks.case`) for a review, a form or a report, with the same rules in their kind's words (`case_surface.home_left`, the one hook in `left`). For a letter: a new case ("Letter request", its decision card in Action requests as its `href`), a case with no date (its date), and a case whose time came (its lead time before its one date, or overdue); its destinations' rows, threads and cards are not listed on their own. A dated case before its lead time is quiet: not on Today. A kept case is named in fixed words. Opened (`home_items`, kind `letter`), its quick briefing and choices come from `letter_surface.home_brief` and `home_choices`: the new case's answers with the date in its yes ("Yes, by Tue Dec 1", "Yes, by another date" with `input: "date"`), a case with no date "By Tue Dec 1" and "Another date", a case whose time came Draft the letter (a line of words) and Change the date (`input: "date"`), a ready letter Submitted per destination (the three nearest) and Submitted: all; then Open it in Action requests; no Done, No reply needed or Later. Its deeper briefing is the briefing on a case (below), for a `case` item as for a letter. A choice runs the bot's `Hooks.letter` (`_home_letter`), as a press on its card does |
| Conversations not done (`chats`) | the conversations whose state is `needs_you` or `waiting` (`WebStore.needs`, `_unfinished`), a stale one too, so none has to be found by scrolling: his move first, then someone else's, then the stale ones, newest first in each (`chats`). Less the ones he put aside and the ones whose card is on the list, and a conversation that is itself a row of the list. Open until he folds it, five at first, a line each with its state at the right (Needs you in the orange; a stale one says how long instead); a tap opens the conversation, and Done there takes it out at once. In both setups, the web chat alone and beside Slack. The count line and the number on a phone's line leave them out: that number means the list |
| Done today (`done`) | the ledger rows closed today, one per mail conversation, each by "You" (the owner's word, a confirm, a send, an archive) or "Tacitus" (a lapse, a sibling, a rule); the requests answered today. A draft that waits for Send is not here: its Send card is a row of the list until he sends it |
| Today's calendar (`calendar`) | today's events from the briefing, each placed by its own start (a declined or cancelled one left out; one that ended `past`). When the calendars on this Mac were not read, or the record of which calendar is yours cannot be, the reason stands in place of "Nothing on your calendar today." (`calendar_not_read`) |
| The briefing (`reports`) | today's text only where the briefing goes to Home alone (`home.briefing` "home"); with "both" (the default) it is in chat and Today shows nothing of it |
| The commute card (`commute`) | where the web block's `home.commute` is "on", Claude is set up on the computer and the card shows (its own morning window, `commute.card`), on a normal day; drawn folded to its one line |
| The forecast line (`forecast`) | `sky.tile`, with the travel and vacation reading of the day (`mode`: an all-day vacation or out-of-office block, a trip or conference block, travel mode or a device in another zone) for the place of its forecast alone |

`stale_after` is midnight or an event's start or end: the app reads Today
again then, for "Due today" and the calendar.

**What is gone, and where its facts went.** The greeting line (the leads,
the owner's model's rewording, the thumbs and their calibration lines, the
tone, the push level), the insight lines (`split_today`, `passed_over`,
`streak` and the rest), "Your next gap ... That is enough for the first 5
things on your list" with Open the first one, the plan's lists ("For now",
"Left for you" against Actions, "For the morning", what travel and a
vacation held with "the rest waits until ..."), the ring and "N done so
far", Since you last checked in, the question of the day (the briefing
post asks it), the "Something needs a look" line and "This page may be out
of date" (the status light says what is wrong with Tacitus), and the
post's "Not checked before sending" line (the post says it). Last week's
closing lines and the patterns in his own work are on Settings, This week
(below). The retired settings (`home.tone`, `home.push`, `home.evening`,
and the `home.minutes.*`, `home.day_starts`, `home.day_ends`,
`home.evening_minutes` and `home.since_max` preferences) are read by
nothing; a block or a store that holds them keeps them, and a save from an
older copy of the app that sends one changes nothing.

**This week** (Settings, This week; `WeekPage`, `GET /api/settings/week`,
`Home.week`). The measured facts Today no longer says, in one quiet place
he opens on purpose, read-only: last week's closing line, built in code by
`closure_scorecard.week_line` and kept in Home's store for the week
(`home:closure-week`), the reply check's line (`reply_check_report`), the
drafts nobody asked for and the archive check's comparison line; then the
patterns in his own work (`home_insight.candidates`, `week_lines`). A
pattern about items names them in the words Today shows for them, or is
not shown: "Budget memo has waited 123 days; 518 items made after it have
closed." A figure about all items names none: "Small items close in about
a day; important ones wait about 9 days." No nudge, no cheer.

**Closed without asking** (Settings, Closed without asking;
`closed_unasked_page.WebSettings`, `/api/settings/closed`, registered
beside Home's page). One page for what the closure policy's quiet and
promoted tiers did (docs/ARCHITECTURE.md, the closure hill climb). GET is
`{"days": 30, "closes": [{"id", "title", "at", "why", "state", "undo"}],
"more", "signals": [{"signal", "name", "hand", "now", "lines"}], "on"}`:
every close made without a card in the last 30 days, the ones that still
stand first, each by the title Today gives it (a kept item by its fixed
name), with its evidence in plain words; then each kind of evidence with
the owner's hand (`ask`, `quiet` or `auto`), what it does now and what it
still needs before it closes without asking. POST makes one change:
`{"undo": "<row id>"}` is Not done on a close that stands (Home's own
reopen: the row opens, the signal is vetoed for it, the row is held), and
`{"signal", "hand"}` is `closure_policy.set_hand`. Both run in the bot's
process, which is the owner's, and only from the owner's own web chat: a
copy that reaches the bot through the relay reads the page and shows no
control. No chat turn and no tool of the assistant's sets a hand: the page
takes no staged request, and `closure_policy.py hand` refuses a process
that is not the owner's.
The page reads the owner's file, the switch and the buttons fresh on each
visit. The bot's own closures keep the policy they cached for up to five
minutes, so a change made from the shell shows on the page at once and
reaches the bot's closures within five minutes.
The ledger's events name the signals, and the assistant's account can
write those: a signal the page has no name for reads "Other evidence"
with at most the start of a name in a signal's shape, and only a kind the
code knows or the owner's own policy file holds gets a row and a choice.

**The deeper briefing** (`preprocessor/home_deeper.py`). Each open
ledger row has a briefing written ahead of the tap and stored, so an
opened item shows it at once: what happened, what is at stake, what
Tacitus does not know, and two or three next steps.

- *Who writes it, and when.* The owner's own model writes it when the row
  or its thread changes: the mail tick (`mail_privacy.py tick`, every ten
  minutes) runs `home_deeper.refresh` after the thread briefs, so a new
  message, a row written from chat or a changed row gets its briefing
  again, four a tick and 200 a day at most. At each morning briefing and
  afternoon update, the hosted model rewrites the briefings of the post's
  items after its review (the list the run keeps beside it,
  `remote_briefing.home_view`) and of the replies owed a day or more, 20 at
  most, kept mail left out, in as few tool-less calls as fit 80,000
  characters (`hosted_pass`, the routing table's `review` model). It runs
  in a process of its own that the briefing run starts after it keeps that
  list, so the post never waits for it. When that call fails, the
  local briefing stands. A tap writes one only when none is stored or the
  stored one is older than the row and its thread: on the owner's own model,
  with the hosted model when it does not answer.
- *Where it is kept.* In an owner-private file beside the local model's
  records (`<private_dir>/remote-llm/home-briefings.sqlite`, 0600), never in
  the ledger. Hosted turns read the ledger (`ledger.py get`), and the
  briefing of a kept thread, written by the owner's own model, must not sit
  where a hosted turn reads more than its level allows. Each briefing
  carries the version of the row and thread it was written from: Home's
  own (`home_items.row_version`, which the item carries as `row_version`;
  never anything that moves with the clock), so the card and the store
  agree on when it is stale. A row that closes loses its briefing.
- *Rows written from chat.* `ledger.py add` and `update` tell
  `preprocessor/home_briefing_queue.py` of the row
  (`ledger.ROW_WRITTEN_HOOKS`, `row_written`). It is a small module with
  standard-library imports only, about 1 ms per write in the resident,
  which cannot cache bytecode. In the resident's chat turn, which cannot
  reach the owner's store, it notes the row's id in the resident's own
  state (`home-briefing-queue.jsonl`, at most 64 KB). The next refresh
  writes the noted rows first, and only when their stored briefing is
  missing or stale by the ledger's own record. The briefing's Ask
  opens where Home's own Ask does (`home_items._room`), and that answer
  is final: with rooms off, never a room.
- *What the card shows.* `GET /api/home/item` gives the stored briefing at
  once (`deeper.state: "ready"`, with `by`: `local` or `hosted`, and `at`),
  with `stale: true` when the row or its thread changed since it was
  written. The app then asks for a new one (`POST /api/home/deeper`); with
  none stored, the state is `none` and the app asks the same way. The lines
  that depend on the moment are added in code when the card is read, never
  stored: how long the other side has waited, his next free time before the
  item is due, and the due day unless the item's head names that day
  already (its reason, "Due Friday": `why_day`, `now_lines`). A step whose
  day has passed is left out.
- *The packet.* It is built in code, read-only: the item's kind and title;
  its ledger row (type, status, dates with their weekday and month in words,
  description, last action, notes, sender); the row's last events with the
  owner's quotes; the thread brief's records (subject, ask, state, the last
  messages' gists, never mail text and never a quote from mail); the other
  rows on the conversation, closed ones with the owner's own close; his
  earlier word on the thread; the linked project's name, summary and next
  step; the calendar up to the due date; the owner's rules for briefings and
  drafting; and the step kinds the item allows. One model call reads it,
  apart from the mail extraction. One call for both was measured on
  recorded messages: no faster, and its briefings held more claims code
  could not check.
- *The answer.* Its shape is strict: three short lists and two or three
  steps. Each step is of a fixed kind: draft a reply saying X, ask them a
  question, offer times (a meeting thread only), wait until a date, mark it
  done, start work on it in a conversation, or hold time before the due date.
- *Code's check of the words.* Code checks every sentence and every step's
  words. A number, a weekday, a month or a name that the packet does not
  hold, a link, an address, or a word tied to the moment (today, ago, a
  count of days) leaves that sentence out, and drops that step. One plain
  line after the sections counts what was left out ("Tacitus left out one
  line it could not check."); a line never leads a section with that. An
  answer with nothing checked is not stored.
- *Code's check of the steps* (`allowed_kinds`, `check_step`):
  - No draft where the answer is the owner's choice or the ask is work, not
    a reply (`draft_gate.owner_choice`, `mail_completion.non_email_work`).
  - No draft, question or task that accepts, declines, consents to or
    approves anything for him (`draft_gate.check`, `answers_invitation`).
  - No reply or question on a thread he said gets no reply.
  - Nothing but Wait and Done on a kept item.
  - Dates after the day it is written and within 60 days, and a hold no
    later than the due date.
- *A step at the tap.* A step that is one of the item's own choices runs as
  that choice (`home_items`), with its Undo: Draft with my words with
  the words, Later: waiting on them with the date (else Later), and Done (else
  No reply needed). A step the item does not offer is not shown, and nor is
  one that repeats a choice the card has (`home_deeper.offered`, read on
  what the step runs, never its label): Done beside Done, No reply
  needed beside No reply needed, Later with a day beside Later or Later: waiting
  on someone (their own day picker gives the day). One button per action
  on a card. Start (with its words), Hold and Ask open a conversation in
  the item's place (its project room, else Ask Tacitus). Its first message
  is Tacitus's: the item's name on the first line (in plain words, at most
  60 characters, cut at a word, as a room's briefing post is named), the
  briefing, the steps it saw and the item's id. Start and Hold then send
  the owner's words and the turn starts; Ask leaves the composer to him.
  One Ask per card: every Home item that is not kept (a reply, a
  question, a to-do, a work case) has Ask among its own choices
  (`home_items`, which opens with this briefing when it is ready), so its
  steps add none. A kept item never opens a conversation. Nothing here
  sends mail, creates an event with people on it or closes a row by
  itself.
- *Bounds at the tap.*
  - One job per item at a time.
  - Two jobs at once, and four more wait.
  - 120 model calls a day. When the day's calls are spent, the card says
    "You reached today's limit of 120 deeper briefings. They start again
    tomorrow."
  - From Home's tick, Tacitus writes the first two items of Today's list
    when theirs are missing or stale. It does this only on the owner's own
    model, one at a time, never while a tap's job runs, and 30 a day at most.
  - A job this process lost (a restart) reads failed, and the next open
    runs it.
- *The record.* Every write is one line in
  `<private_dir>/remote-llm/home-deeper.jsonl`, with no content: the kind
  (ingest, tap, prewarm, hosted-pass with the run id), the route, the
  model, the seconds, the tokens, and what code refused.
  `home_deeper.py usage` sums the days. `home_deeper.py backfill --limit N`
  writes the open rows' missing briefings, N at a time and resumable.
  `--dry-run` counts them.
- *The event.* The `home-item` event (`{"ref"}`) goes out when a tap's job
  starts and when it ends. An app that shows the item open reads it again.

**The briefing on a case** (`preprocessor/case_briefing.py`). A case is
one piece of work someone asked the owner for that ends with something
delivered: a letter, a review, a form, a report, or a kind a plugin
declares. Its Home item (kind `letter` or `case`) and its block in Action
requests show one briefing, built the same way for every kind: the case
from the store (`cases.case`, `case_events`), its next steps from what the
store allows (`cases.moves`), and every word from the kind's declaration
(`cases.kind`) and its surface words (`case_surface.words`). No line of
it is written for one kind.

- *Code's lines, read when the card is read.* Now: the nearest date with
  the days left, an overdue part first, and his next free time before it.
  Since you last looked: each new message from them with its gist (from
  Summary up; the rows' mail records, and the store's `message` events for
  mail no row holds), a moved date, a file that came in, a part marked
  delivered, counted from his last look before this visit (`Store.look`:
  opening the Home item or the case's block in Action requests is a look,
  the latter through the app's read of the block's thread, the web
  front end's `thread_opened` hook and `web_requests.looked`; a visit ends
  after 30 minutes). What was asked: the case in its kind's words, when
  its first mail came (never the day the case was written), who asked, his
  answer with its day only from his own decision (a decision a migration
  carried over, marked "recorded before letter cases", shows no day), their
  last message. The parts, in the kind's words ("The destinations", "The
  reports", "The forms"): each part's date, state and how it goes in. What
  came in: the materials by kind, with file names from Summary up. Still
  missing: the work (the kind's word: the letter, the report, the answers),
  a material the kind wants (`Kind.wanted_materials`), a date, how to send
  it. Facts are never stored, so they are never stale. An event that only
  restates the case's start, or that a migration wrote, never shows.
- *The model's part, stored.* What happened, what is at stake by the
  nearest date, what Tacitus does not know, and two or three next steps.
  It is checked as a row's briefing is (`home_deeper.checked`): a number,
  a day, a month or a name the packet does not hold reads "Tacitus could
  not check this."
- *The steps* are chosen only from the moves the case allows now (the
  store's `cases.moves`, with code's rule beside each, `allowed_moves`) and
  checked in code (`check_step`): draft the work (once he said yes, never
  on a kept case), ask for what is missing (when the kind wants a material
  the case lacks and there is an address; he confirms, and the draft waits
  for Send), set the case's one date (while it has none; a date the records
  state, else he picks it with the date picker), mark a part delivered (only where its work
  exists; he confirms), open a part's link (from Summary up; nothing is
  posted). Saying no is never a step: the case card's own Decline button
  stays his. A step runs the same path as the matching button on the case's
  card: `home_items` posts it as the kind's choice
  `<letter|case>:<answer>[:<part>]` (answers `draft`, `yes_ask`, `date`,
  and the kind's delivered word) through `Hooks.letter` or `Hooks.case`,
  even where Home's own choices do not list it, and the bot's handler
  checks the case and the part again. A step of a briefing older than the
  case is refused.
- *A store that waits for its migration* (the first letter tables still
  hold rows until the owner runs `cases.py migrate --apply`): the briefing
  only reads, so it reads them through the store's own temporary views and
  writes only its own table. A press on Home that the store refuses
  (`cases.MigrationPending`) says what a press on the card says, "I could
  not do that. Ask me in Ask Tacitus.", and nothing is done.
- *A fault is shown, never hidden.* A failure inside the briefing's hook
  (a wrong name, a broken read) is logged with its trace and the card says
  "Tacitus could not read this briefing. Try again in a minute.", never
  that there is nothing to read.
- *The packet* holds the kind, the counterpart (from Facts up; a name,
  never an address), the parts by number (their names from Summary up)
  with dates in words, states and methods, the materials by kind (file
  names from Summary up), what is missing, the case's events in code's
  words, the last messages' gists from the case's mail records (from
  Summary up), the owner's rules and the moves. It never holds a file's
  contents (the letter, a statement, a CV, a paper), a rating or a form
  answer, a link (a portal link can carry a key) or an address. File names
  and kinds are enough to say what came in and what is missing; nothing in
  the briefing needs more.
- *Stored and refreshed* as row briefings are, in its own table of the
  same owner-private file (`case_briefings`, with `case_seen` for the
  looks), keyed by the case version (`cases.version` with the case's mail's
  latest records beside it; never the clock) and the keep level. The mail
  tick writes the stale ones on the owner's own model, two a tick and 40 a
  day (`refresh`); the briefing run's hosted pass rewrites the cases on
  Home's list at Summary and Full (`hosted_pass`, one call for them all); a
  tap writes one only when none is stored or it is stale. A kept case runs
  on the owner's own model alone (a level that cannot be read is Local),
  gets no draft, no ask and no conversation, and with no local model shows
  its facts and says so. A closed case loses its briefing.
- *In Action requests* a case's card (`letter` and `case` cards alike)
  carries the same briefing, less the parts, what came in and what is
  missing (the card lists them), as `briefing` on its block
  (`web_requests.context`): the app shows it above the card's buttons under
  "What Tacitus knows", folded past a few lines, and Show more unfolds it
  in place, the card's field and its words as they were.

    case_briefing.py packet --case <id>        the packet, read-only
    case_briefing.py refresh [--limit N] [--dry-run]
    case_briefing.py sample --case <id> ...    a dry run on the owner's own
                                               model; nothing stored

**The briefing.** On the web chat alone (Slack and a shadow keep the
post), the morning briefing and the afternoon update go where the web
block's `home.briefing` says (Settings, Home, Your briefing). "both" (Chat
and Home, the default): each one posts in Ask Tacitus, a message he can
answer in a long reply, and Home keeps a copy; the post's own push says it
is there, and Home sends none. "home" (Home only): it is handed to Home
alone (`chat_notify.post(..., home=<agent>)`, from run-agent.sh) while
Home's tick ran in the last five minutes: the text is kept
(`home:report:<agent>`), a `home` event goes out, and one push says Home
has it ("Your morning is ready"), under the Briefings switch and quiet
hours as the post's own push was. "post" (Chat only): it posts and Home
keeps no copy. run-agent.sh hands the text alone, after the pre-send
review and the audit: Today never lists the post's own list, so what the
review dropped, held or rewrote changes nothing there. The review reaches
Today through the ledger: a "done" verdict is a close proposal ("Looks
done?"), a held reply is its question in the reply queue. A record an
older run stored with its list (`view`) is read as its text alone. The
call returns True, so run-agent.sh writes the post marker
and the sentinel's "A briefing is missing" and "An afternoon update is
missing" keep working. With Home only, Today shows each of today's texts folded under
the list ("This afternoon's update", "This morning's briefing"), as the
post would have shown it, with Ask, and the push opens that text
(`#/home/<agent>`); it waits for the end of quiet hours, and Today in view
on any device before then drops it. With Chat and Home the text is in chat
and Today shows nothing of it. With Chat only, Home not running, or on any
failure, the briefing posts in Ask Tacitus alone.
The weekly review still posts.

What the post carried, and where it is now:

| The post carried | Now |
|---|---|
| Get done today, Flexes, the calendar line, Quietly handled, Drafts ready, Answer needed, the Replies owed line, the counts | Home's lists, built from the same data, and the text itself under "This morning's briefing" |
| A reply under the post about an item | Ask on the item (or Ask on the briefing): a new conversation about the item, which the next briefing reads among the owner's messages |
| The question of the day (`:seedling:`) | in the post, as before (Today has no question card) |
| The push "Your morning briefing is ready" | "Your morning is ready", opening the text on Today |
| Send cards, Looks done?, the Replies card, hand-offs, timed alerts | unchanged: their own cards and posts (Action requests, Ask Tacitus) |
| A project room's slice of the briefing | none: Home lists every item, and the room keeps its conversations. `"briefing_rooms": true` in remote-llm.json brings the slices back (docs/llm-lanes.md, section 1) |
| The post marker for the sentinel, the update line, the usage tip's day | unchanged: the handed-off post counts as posted |

**The app.** `#/home` is Today; `#/home/morning-briefing` and
`#/home/afternoon-catchup` open that report on it; `#/today/<names>` (a
push about some items: A push names its items, below) opens Today with the
rows it names marked and in view. On a phone upright the line above the
composer opens it. On a computer and a phone
on its side Today is a slim column at the right of chat (Home beside the
conversation). Nothing stands over chat. Today starts with the forecast
line where weather is on (Weather, below), then the count line, which
heads the list at every width ("7 things. 2 due today, 1 overdue."); on a
phone the line above the composer carries the number. A row
is one or two lines: its title on one line (cut, the whole in its
tooltip), and under it its reason, its project's colour and Working; its
urgency edge at the left; a menu (the dots at its right) holds its quick
choices that need no model (Done, Not done, Later and its days, No reply
needed), which also show under it while its thread is open. A row opens
its thread in the chat pane (Home items, below); a Send card opens in its
item too, with its own buttons. A list longer than a screen or so (10
rows) folds behind "Show N more", in the same order: a fold, not a
judgment; a row a push named is never under it. Under the list, each
folded to one line: Open, not now; Done today; Today's calendar; To read;
the briefing where it goes to Home alone; the commute where it is on; Give
a file last. A conversation opened from Today goes back to it. The app
reads Today on a visit, on each `home` event, on a card or status in
Action requests, on a `light` event, when its stream opens again and every
five minutes while it shows; a write to the ledger brings the `home` event
in a few seconds (`home.moved`, asked every `HOME_LOOK_S`); a part the owner opened stays open through a
redraw. Today in view clears its push on every device and drops one held
for the end of quiet hours, as a thread in view does (`/api/push/seen`,
tag `home`). Settings has a Home page with where the briefing goes and
where the owner answers (In the conversation, a new install's default, or
On Home: Where you answer, in Home beside the conversation), each saved
on change, and a This week page that only reads.

**Kept mail.** Home's payload goes to the browser and through the relay,
and a conversation started from it goes to a hosted model, so an item kept
from hosted models below Summary (`keep_gate`, docs/remote-llm.md, "Keep
from frontier models") shows there as the post shows it: in code's fixed
words alone (`keep_gate.kept_line`). At `local` that is the message's
date ("A kept message from Nov 17 needs you. Open it in Outlook."), at
`facts` also its sender and subject as the headers give them; Open in
Outlook looks up its thread's link when pressed. On a Gmail or a Mac mail
install the line says "your mail app", with no button. Every item Home lists
gets its level from one shared check (`home_screen.mark_keep`, on
`keep_gate.levels`): the replies owed, the open rows behind the ranking,
the rows closed today, and each request by the rows and thread its card
names. A kept item
carries no other words: no name, no project, no line of the post, and no
Ask; opened with one list, it shows its mail as a Send card shows its
quoted thread, and its note goes with code's fixed words alone (Home
items, The item unfolded); a request keeps its block in Action requests, and So far
today names a kept row "A kept message". An opened item whose mail is kept
only because an applicant wrote or is quoted in it has Show this thread to
Tacitus, with a line that asks first; each item of a thread the owner
opened, a closed one too, has Keep it private again
(`home_items.keep_choice`, `Hooks.keep` and `Hooks.show`,
`preprocessor/thread_keep.py`; docs/remote-llm.md, "Open one kept
thread"). The bot decides again at the tap whether the thread may open,
the answer carries the item at its new level, and a step of the deeper
briefing never runs either choice. Where the keep list or a rule keeps the
thread, one line says so in place of the button; with no local model it says how
to end that rule in chat too. Settings, Models lists the
opened threads with the same button ("Private mail you opened"). When the keep check cannot run,
every item from mail reads `local`. The folded briefing is the post's own
text, whose kept lines are already fixed.

**Away from home.** `/api/home` carries mail-derived words (titles, who
wrote) as `/api/requests` and the threads do; a relayed device reads it
the same way, sealed end to end. The Settings page changes
only in the owner's own web chat. The health room and debug-only content
never reach Home.

### Weather

One line at the very top of Today says the forecast for the rest of the
day, or of the night after sunset, where the owner is: "Rain from 3 pm",
"Rain 3 to 5 pm", "Dry today, high 44°", "Clear tonight, 19°". On the day
he flies it is the forecast where he flies to, named: "Zurich: snow from
3 pm" (Where he goes today, below). One line, never two. It is the
one fact about the day that Today carries. Nothing stands above the
conversation: no picture of the sky, no date, no place label, no
temperature beside the line, no time of the reading and no sunrise or
sunset time, at any width. The line is in the tray on a phone and in the
column beside chat on a wide window, and in a project's Today too.

**The bot's side** (`preprocessor/sky.py`). Home's payload carries `forecast`
(`sky.tile`, one call in `home_screen.build`): `{"line", "ask"}`, or
`null` with weather off. The payload has no `sky` key: a copy of the app
from before the line draws a picture from that key and cannot draw Today
from a line, so such a copy, still open after an update, shows Today with
no line until it is updated. `line` is the forecast, built in code from the
hourly forecast (`sky._line`); no model is asked. `ask` is "Where am I?"
on a trip with no place, else empty. The first match wins:

| Now | The line |
|---|---|
| Something falls (drizzle, rain, heavy rain, sleet, snow, heavy snow, storms) | "Rain until 4 pm"; with no dry hour ahead, "Rain all day" or "Snow all night" |
| Dry, and something falls later | "Rain from 3 pm"; when it stops before the day or the night ends, both hours: "Rain 3 to 5 pm", "Snow 11 am to 2 pm" |
| Dry, and the wind is at 39 km/h or more | "Windy, 32 mph" |
| A dry day | "Dry today, high 57°" |
| A dry night | "Clear tonight, 19°", "Partly cloudy, 23°", "Cloudy tonight, 30°", "Foggy tonight, 30°" (the lowest hour) |

- From 3 am to sunset the line covers now to midnight; after sunset it
  covers the night, to sunrise. Sunrise and sunset are computed in the bot
  from the time and a latitude and longitude, with no network (the NOAA
  solar formulas); they are never shown.
- The place stands before the line only when the forecast is not for the
  owner's home: "Near Lisbon: rain from 3 pm", "Seaport: rain from 3 pm",
  "Here: rain from 3 pm" where no city is near, and "Zurich: snow from
  3 pm" or "ZRH: snow from 3 pm" for a destination, as the calendar names
  it. At home the line names no place. Every hour the line says is on the
  clock the owner reads (the zone he is in). A calendar place's line (a
  destination's) is on that place's own clock: at 8 am at home, "Zurich:
  snow from 10 pm" is 10 pm in Zurich, and "today" and "tonight" are
  Zurich's. The weather's answer names the place's time zone (`tz` in the
  reading kept); with an answer that names none, the line is on the clock
  he reads.
- The line shows while the reading kept for that place is under three
  hours old. After that nothing shows, until a new reading comes.
- The weather (WMO codes, mapped to what falls in one table, `sky.WMO`)
  comes from a provider behind a small interface (`sky.PROVIDERS`;
  Open-Meteo by default: free, no key, worldwide). Only an owner process
  asks it (the bot, from Home's live read, `sky.read`), never the resident,
  the browser or a test.
- **What leaves the machine.** Weather is on by default, and a request
  goes out only for a place the owner, his phone or his calendar gave: a
  saved home place, a place his phone sent with his permission (Follow
  where I am), a "Where am I?" place, or a calendar place (a trip block's,
  or the place today's flight goes to, so on the day he flies the rounded
  place of his destination is sent too). An install that
  never gave a place asks nothing; the city of a time zone alone is never
  asked for, and neither is a destination that no table here knows. One
  read asks for one place, the one the line is for. The request is one HTTPS GET to `api.open-meteo.com` with the
  latitude and longitude rounded to one decimal (about 11 km) and the
  names of the fields asked for, with `timezone=auto`, which asks the
  service to name the time zone of that place; the machine's internet
  address is seen as by any website. No name, no time zone of the owner's
  and no unit leave it (it asks in metric and converts here). At most one request every 30 minutes, a
  failed one included, at least a minute apart whatever the place, one at
  a time, and only while a device reads Home or one looked in the last two
  hours. Each request is in the owner-private outbound log
  (`outbound-owner.jsonl`). The answers are kept in the owner-private
  `sky-weather.json`, each place's apart (`{"tried", "places": {"40.0,-105.3":
  {"tried", "at", "now", "hours", "tz"}}}`, the four places last tried): home's
  and a destination's stand side by side, so the line goes from one to
  the other and back with no new request while each is under 30 minutes
  old. Turning Weather off in Settings stops every request.

**Where he is**, never guessed from mail (`sky.where`): at home, the home
place he saved, else the principal city of the home time zone (from
tzdata's `zone.tab`; no forecast is asked for it). While Home's mode is
travel or vacation: the place "Where am I?" set on this trip (in the same
time zone, younger than `home.sky.trip_days` days, 14 by default; it is
not used once he is home); else today's trip block on the calendar when
its location has coordinates, or a city a table here knows (the address's
city, else a part of a location typed by hand: "Zurich", "Tokyo, Japan",
"Hall 2, Boston, MA"; the tables are under Where he goes today). When the
location names no place the block's title is read: the town after "to",
"in" or "at" ("Trip to Boston", "Away in Boston"), else the town in its
own capitals ("Zurich trip", "Travel: Zurich"). A title's town is one a
large airport serves, so "Easter trip" names no place. Else, in another
time zone (the device's, or travel mode's), that zone's city, with no
forecast. The line's place then holds a button: "No forecast for this trip
yet. Where am I?" reads this device's location on that tap alone (the
browser's own permission prompt) and sends it to the owner's own Tacitus
(`POST /api/home/here`, `Home.here`, a chat action like a reaction, so a
phone on the relay can send it), which keeps it for this trip.

**Where he goes today** (`sky.destination`), from the calendar alone and
never from mail. On the day of a flight the line is the destination's,
even while his phone is still at home; once the phone sends a place
farther than `home.sky.trip_km` from home, that place stands, as on any
trip. Two sources, read from today's and tomorrow's events in the
briefing, each by its own start day (the cancelled and the declined are
left out):

- **A flight** (`sky.flight_to`): a timed event of today that is a
  flight, in one of these forms. Its title starts with "Flight" and says
  where it goes after "to": "Flight to Zurich (LX 39)", as a calendar
  writes one from a booking, or "Flight to ZRH". Or its location is an
  airport (the word "airport", or a large airport's code in brackets or
  at its end: "Terminal 1 (DEN)", "Denver DEN") and its title says where
  it goes after "to": "UA 234 to Boston"; the location of a flight is
  where it leaves from, so it never names the destination. Or its title
  holds two large airports' codes with an arrow between them ("DEN →
  ZRH", "DEN -> ZRH"); it goes to the second. A dash, ">" or "to" counts
  as the arrow only beside a flight's number ("UA 123 DEN-ZRH"), the
  word "Flight" or an airport, since two months can look the same
  ("MAR-JUL"). With several flights in the day the
  last one names the destination, so a connection gives where he ends
  the day; a flight home that has not left yet does not count, so a day
  trip keeps its place until he flies back, and after the flight home
  has left the day has no destination. A connection whose last flight
  cannot be placed (its title starts with "Flight" or holds a flight's
  number, and no table knows where it goes) is no destination: the city
  he changes planes in is never named.
- **A trip block that starts today**: the all-day block of Where he is,
  with its place. On its first day it stands even while the phone is at
  home; on its later days a phone at home means home. A block that starts
  tomorrow changes nothing today: the line stays home's and turns to the
  block's place on the day.

A destination is placed with what Tacitus ships, and nothing is looked
up anywhere: an event's own coordinates (a block); a city tzdata names a
zone after; a town a large airport serves or a large airport's code,
from the airports table (`preprocessor/sky_airports.tsv`, built by
`scripts/sky_airports.py` from OurAirports, public domain: each large
airport with scheduled flights, its code, its place to two decimals and
its town, 1,149 rows; where the source's town is not the city a flight
names, the script adds the city: "Frankfurt", "Milan", "Lyon", "Venice",
"Delhi" and a few more). Names compare without accents or capitals. A town
name that two airports farther than 100 km apart share ("Portland") is
in no table, and a regional airport's town is in none either: such a
destination, like any the tables do not know, is no destination, so the
line stays where it was (home's, on the morning of the flight) and
nothing is asked of the weather service for it. A destination nearer
home than `home.sky.trip_km` is home and is not named. The line is for
the rest of today at the destination; the evening before a morning
flight still shows tonight at home, and on an overnight flight the line
is the destination's day before he lands.

**Follow where I am** (on by default; Settings, Home, Weather) keeps the
forecast where the owner's phone is, not where the machine running Tacitus
is. Two signals, both from his own devices to his own Tacitus, and both
kept only while Weather is on:

- The time zone, free and with no permission: every read of Home sends
  the device's zone (`tz`) and a key the browser keeps for itself
  (`dev`, its own storage); the bot keeps each device's zone in the
  owner-private `sky.json` (`devices`), written when it changes and
  about once an hour while it does not (`sky.note_zone`). A new zone on
  a device is a sign he moved.
- The place, once he allowed it: when the browser already may tell where
  it is (`navigator.permissions` says "granted"), Home asks for it at
  most every `home.sky.follow_hours` (12 by default, twice a day) and at once after a
  zone change (the payload's `forecast.want`, which the front end adds while
  weather is on, with or without a line), and the page sends it rounded
  on the device to 0.1 degree (about 10 km; `POST /api/home/here` with
  `auto`), which the bot rounds so again (`sky.note_place`). The
  browser's own location prompt opens only from his tap on "Follow this
  device" in Settings; when the browser says "denied", Home never asks
  and Settings says where to change it.
  A place holds for those hours, and after them for as long as no
  device was seen in another time zone since (`sky.followed`): a phone not opened since last night keeps the
  forecast where it was, and does not fall back to the zone's city.

Where the forecast is for (`sky.where`): the place "Where am I?" set on
this trip wins while it holds, until a place his phone sends after it
is within `home.sky.trip_km` (80 km by default) of home; else the newest
place younger than the follow hours, from any device, is a trip's place
when it is farther than that from home; else where he goes today (above),
ahead of a phone that is still at home; else home when the phone's place
is nearer than that
(with no home place set, home is only the zone's city, so the forecast is
then for the device's own place, with no name before it; and on a day
that is no trip that place is home however far from the zone's city it
is, so a home far from that city is not named as a trip every day);
else, away, today's trip block or the zone's city as before; else the
newest zone seen, when it is not home's, places him roughly at its
city from the zone table shipped with Tacitus (`preprocessor/sky_places.bin`,
from tzdata's zone1970.tab, public domain), with no forecast and the
Settings line "Roughly placed from your phone's time zone". A zone alone
never outweighs a place younger than the follow hours, so a computer at
home does not pull the forecast back while the phone travels. Only devices at
the owner's full level report (`_may_follow`): his own web chat, or a
phone paired on the bot's own origin and approved at "all"; never a
device paired on the relay's origin below "all", nor a computer handed
the hosted copy. Travel and vacation modes are as before.

What is kept: each device's last zone and its last rounded place, with
their times, in `sky.json`, at most 8 devices. None of it leaves the
machine; the weather request sends only the rounded place the forecast is
for. Turning Follow where I am off, or Weather off, stops every report and
deletes what was kept, and the trip's place with it. An install that was
off before the reports stopped with Weather may still hold some: the next
read of Home deletes them (`sky.read`).

Not the IP address: the phone reaches Tacitus through the owner's
tailnet or the relay, so the bot never sees the phone's public address;
placing an address needs a third-party service or a large database; and
mobile carriers place addresses far from the phone.

**Settings** (Settings, Home, Weather; `/api/settings/sky`, the
owner-private `sky.json`; or `python3 preprocessor/sky.py
mode|place|units|show|tile` as the owner): Weather, one switch, on by
default (a file that says "off" stays off; any other saved value,
the "sky" of an older version among them, means on); Units,
temperature in °F or °C and wind in mph or km/h, by default from the
country of the home time zone (°F and mph in the US); Follow where I am
(above), on by default, with its line saying where it follows and the
"Follow this device" tap; the home place, a name with a latitude and longitude, which "Use
this device's location" fills from the browser's location on a tap (the
boxes only: Save place sends them, to the owner's own Tacitus alone).
With Weather off the page shows its switch alone; when turning it off
is not saved, the switch goes back on, so "Not saved: ..." shows under the
home place. The page's data is
`{"weather", "temp", "wind", "follow", "following", "place", "note"}`, and
a save takes the same names. Only
the owner's own web chat saves them, as for every settings page. Enter in
a Settings field never closes Settings (its pages are one dialog form); in
the home place it saves the place.

**The app's side.** `foreLine` in `app.js` draws the bot's `line` as one
quiet line (13 px, the muted colour), the first thing in Today's pane
above the count line, and the first thing in a project's Today above its
name; with `ask` it is a button a finger high that holds the line's words
and "Where am I?". With no line and no ask, or with `forecast` null, nothing is
drawn and no room is kept. A long line wraps inside the pane. The page
holds no picture, no stylesheet and no file for the sky.

### One list

Home is the one place to act (`WebFrontend.one_list`, the web block's
`home.one_list`, on by default while Home runs; never in shadow mode, and
never on Slack, which keeps its DM cards). Every card whose press needs no
confirmation token is a Home item with that card's answers, and a press
there runs the code the card's button ran, through Home's hooks into the
bot (`home_items.Hooks`):

| Card it replaces | Home item | Its answers run |
|---|---|---|
| A reply that waits (the daily blocks, a turn's question or could-not card) | `reply` or `question`, from its first day | the Replies card's draft turn and No reply needed (`_home_draft`, `_home_not_needed`) |
| A close proposal | `proposal`, "Looks done": Done (after its Undo), Not done | the close card's Done and Not done (`_home_close`: `ledger.py confirm`, `reject` then `hold`) |
| A close made at once (the auto-close note with Not done) | its row in So far today, with Not done | the note's Not done (`_home_reopen`: the reopen, then `hold`) |
| A work case's decision, date and block | `letter` or `case`, with "Is this the same person?" first while that is open | the case card's press (`_home_kind`) |
| "Which one was it?" | `which`, "Answer needed", one button per answer | the card's pick (`_home_which`, `case_surface.answer_which`) |

- **No card.** With one list on, the bot posts none of these in Action
  requests: the reply tick, the close cards, the close notes (their mail
  is still archived and the row marked told), the case cards, the date
  notice and the case notes all leave them to Home. Each card record the
  case ticks keep stands for a card with none (`home`), so a case is asked
  once, and a loud rung or a new message notifies again as its card would
  have.
- **One push to Today, naming its items.** What first needs the owner
  pushes once (title "Today", tag `home`, high, at once): "N replies wait
  for you." from the reply tick's hour (the replies that still wait: one
  with a live Send card or sent is not counted), "This looks done." or "N
  items look done.", a case's card title. Its tap opens Today on the rows
  it names (`#/today/<row ids or case ids>`, the bot's `_home_url`): they
  are marked and scrolled into view, never under the fold; a name no row
  carries any more says "What that notification named is off your list
  now." Once per reply, proposal or case step (`home-pushed.json`,
  owner-private).
- **An item opens in its thread, and a note is the one way to start a
  turn** (The action list and the item's thread). Its row keeps Done, Later
  and No reply needed; Draft and Ask leave it. Its thread shows its mail,
  what Tacitus has, its conversation and one box whose words start one turn
  in the item's one conversation.
- **A reply Home starts stays with its item.** A reply turn Home started
  before the note box (Draft a reply, Tell Tacitus what to say or an
  answer, now only with one list off) runs in the item's one
  conversation (below), not in Action requests; the owner stays on Home.
  With one list off it runs in Action requests, and the open item still
  becomes its Send card.
  The item says "Drafting the reply." and offers only Ask while
  the turn runs (`Hooks.turns`, the bot's turn record with no card); once
  the draft's Send card is up, the request takes the item's place and its
  ref, so the same block becomes the way to its Send card ("Send email",
  Open it in Action requests). A turn that wrote no reply shows why on the
  item for a day ("The reply was not drafted: ..."), with its choices; a
  question it asked is the item's question. The Send card itself stays in
  Action requests, behind its token.
- **One conversation per item.** An item's conversation is kept in
  `item_threads` (under its mail conversation id, else `row:<id>` or
  `case:<id>`): a note goes to it and keeps the one it opens (Ask did,
  before the note box), a reply turn and a case's turn (Draft the letter)
  run in it. A
  new one opens in the item's project room, as Ask's does; never for an
  item kept from hosted models below Summary, which has no Ask and whose
  case turn opens in Ask Tacitus.
- **A draft for an item delivers the item.** A turn Home starts for one
  item (a note, Reply with times, Draft) and any turn in the item's one
  conversation is about that item; the bot binds the item's rows to each
  draft the turn makes (`item_drafts.bind_turn`, `draft_events.bind`; the
  conversation's record keeps the rows, `item_threads.item_of`). The send
  closes the item as well as the reply row on the draft's thread, whatever
  the model passed as `--ledger-id`, where a send may finish the row
  (`ledger.send_finishes`); a row that closes on a submission or an event,
  or that waits on someone else, stays open with no proposal. While the
  send is under way its request is not listed and holds its row's place,
  so the row's own item never comes back under the same ref in the seconds
  before the send closes it.
- **An invite for an item settles the item.** An invite staged in a turn
  about an item is for the item's rows (`item_drafts.event_rows`), kept
  with its Create card's payload owner-side. Create closes a row declared
  to close on its event, says so on the card's line, and leaves any other
  row on Home with a proposal ("Tacitus thinks it is done: you created an
  invite for it") for Done or Not done.
- **Edit stays in that conversation.** Edit on a Send card asks for the
  change in the conversation that asked for the draft, as before; a draft
  whose conversation is in Action requests, or that has none, is asked
  about in its item's conversation (by the draft's mail conversation),
  kept for the item when it is the first. The card's line says "The
  revised draft shows on this card.", and the revised draft draws the
  same Send card again in place (`_refresh_send_confirmation`, with its
  new fingerprint): no second card, no line on the old one, and a pointer
  only in a conversation the card's own pointer is not in.
- **Needs you is part of Home.** The app has no Needs you entry and no
  count of its own, and `#/needs` opens Home. Each conversation whose
  state is `needs_you` (by a rule or the model; `WebStore.needs`) is an
  item of kind `conversation`, "Answer needed": its first line, the
  state's reason, its room as the tag; Ask opens it, Done is the thread
  header's Done (`web_set_state`) after its Undo. A conversation about an item
  already on Home is not listed again: one that names its row or mail
  thread (`thread_state.link_keys`, Home's own "(item ...)" line), or one
  that is an item's own conversation. Only one whose last message is
  the assistant's question or card to the owner waits on him
  (`thread_state.asks_owner`: a live card, a failed card or turn, a
  message that asks); one that ends otherwise is not listed, and one
  whose question is older than `thread_state.WAIT_S` (five days, the
  owner's choice; he answers 96 of 97 such questions within two) is Still open until
  a new message lands. An id in its text that is no ledger row, case or
  merge names no item (`_real_ids`); a merged id names its primary. A
  conversation that waits on someone else stays off Home, with its
  sticker.
- **Action requests holds what needs the lock.** Its list and its count
  leave out the card kinds Home holds (`action_requests.HOME_KINDS`,
  `listed`) and a reply turn's own thread; in practice it is the gated
  cards: Send, Schedule, Create, Reschedule, Delete, Publish, and a
  plugin's.
- **Turning it on.** Each card of those kinds still live in Action
  requests gives way once with one line, "This is on Home now."
  (`_settle_for_home`), and its row or case is a Home item.
- **Turning it back.** Settings, Home, Where you answer: In Action
  requests (`"one_list": false`). The bot reads it at once: the next ticks
  post the cards again (the replies the same day, a proposal Home held, a
  case Home asked), Home lists them as requests as before, and the Needs
  you entry comes back.
- **Where you answer: in the conversation.** The third choice (`"cards":
  "thread"` beside `"one_list": true`; On Home is `"cards": "dm"`) keeps
  one list and moves the gated cards a conversation asks for into that
  conversation (`WebFrontend.cards_in_thread`; the bot's `_card_home`). A
  Send, Schedule, Create, Reschedule, Delete, Publish, browser or plugin
  card that a turn in a thread of Ask Tacitus, Scheduling or a project
  room produces is posted in that thread, under the reply, and its state
  changes on the same message: the status line of a press (Sent,
  Created, Cancelled, Not sent), a revision or an edit drawn in place
  with its new fingerprint (`_refresh_send_confirmation`), a draft that
  changed before the press drawn again with the reason in `failed`
  (`_recard_in_place`), a send from the mail program, a deleted draft and
  an answer you wrote yourself in the mail program ("You answered this in
  Outlook. The draft is still in your Drafts."; Home then leaves out that
  reply until they write again) as its status line. No
  pointer goes into that conversation and no outcome line is echoed there
  (`_post_result` posts only where the card is not); a publish's or a
  plugin's result line is on the card. Edit
  asks for the change in the same conversation, under the card, with no
  line pointing at the card. A revision asked in another conversation
  leaves one pointer there (":lock: The Send button for the revised draft
  is in its conversation: open it", which `thread_state.POINTER_RE`
  reads). A reply drafted from Home runs in its item's conversation, so
  its Send card is there, and the item's block links to it ("Open it in
  its conversation", `home_items.OPEN_THERE`). A card from no
  conversation (a cron run, a morning briefing's draft, a plugin's job),
  from the DM, from a thread the store does not hold, or from an archived
  room keeps the DM, top level, with its pointer as before; so does a Schedule card
  whose draft changed before its press, which retires and posts a new
  card. Every place of the web chat holds the owner and the bot alone,
  so the card shows nothing to anyone the DM would not; a device the bot
  does not let press cards sees it greyed out, as anywhere.
  While the `home` block stores no `cards`, the store's own record
  decides (`WebStore.cards_default`, the meta key `cards_default`, written
  once when the store first opens): a store made then is a new install's,
  "thread", so a new install starts with it; a store from before is
  "dm", so an install from before keeps On Home, its cards in Action
  requests, until the owner picks the choice (`home_screen.card_place`).
  A save of Settings, Home writes the place in force as `cards`.

### The action list and the item's thread

Home at the left is an action list; the conversation pane at the right is
where anything that asks the assistant happens. The owner's report that
set this shape: he acted on an item on the left, sent its email, and
nothing showed on the right and the item did not leave the list.

- **The list.** Today is one compact list (Home, The app, above): a row
  is its title and its reason, its project (a chip in the project's
  colour), its mark (Working while a turn or a press is under way; "Sent
  11:34. Still open: due Friday." where a send moved the row on and did
  not finish it: `after`, below), and its menu of the choices that need no
  model (Done, Not done, Later and its days, Later: waiting on them, No
  reply needed: the row's `acts`). Rows never open in place. Today is one
  column at every width.
- **The item's thread.** A tap on a row (or Enter on it) opens the item on
  the right (`#/item/<ref>`; the row is marked): a header with Back, the
  item's title, its kind, how urgent, its project in its colour and its
  state; then its context (the email in its fold, what Tacitus has, the
  deeper briefing, the row's own buttons (`acts`: Done, Later and the rest,
  so an item opened from Today on a phone, where the tray closes, still has
  them; its row shows no menu while it is open), then the choices that are
  not on the row, such as Reply with times); then its conversation with the assistant (the item's one
  conversation, `item_threads`; GET /api/home/item carries it as `thread`:
  `{"channel", "thread_key"}`, else the one its last note went to; Tacitus's
  first line about the item is the context above and is not drawn twice);
  then its card where it has one, with the card's own renderer and press
  path (a card in its conversation among its messages, a card in the card
  channel under them); then a box whose placeholder says what typing does,
  "Tell Tacitus what to do with this", with its quick answers above it. What
  is typed there is the item's note (`POST /api/home/act`, choice `note`):
  his words go to the item's one conversation and one turn reads them,
  answers, drafts or both, and the chat pane shows the turn as it comes
  (the stream's messages in that thread) and Working until it ends. An item
  that takes no words (a request, a room) says what to do instead. An item
  with no conversation yet gets one on the first thing typed or tapped
  that asks the model, in its project's room or the main conversation,
  never in the card channel: opening an item to read it starts nothing, so
  ten looks leave no ten threads in Everything.
- **Every choice that asks the model runs in the thread.** A note, Reply
  with times, Send an invite and an answer chip open the item's thread when
  they are pressed elsewhere. The row shows Working and chat shows the
  owner's words, the turn and its result (the draft's card).
- **Acting finishes the item.** Done, No reply needed and Later take the
  row off the list at once: it is its line and Undo until the window ends
  (`undo_until`), then it goes. A card pressed in the thread (Send, Create,
  Not needed) shows Working on the row until the bot's answer, then the row
  is the card's status line ("Sent.") for a moment and leaves. The press is
  tracked by the card's own id (`S.pressed`), so the answer settles the row
  whatever the item's read says meanwhile. The thread stays on the item
  with its outcome until the owner moves on; once Home no longer lists it,
  it says so and offers the next item ("Next: <title>").
- **A swipe on a touch screen.** In Today's list (the tray on a phone,
  the column beside chat on a wide touch screen) a swipe to the right on
  a row makes Done, and a swipe to the left makes Later until tomorrow
  (`rowSwipe` in app.js). A row moves only toward a choice its menu has:
  one with no Done does not move right, one with no Later does not move
  left, and a letter, a card that waits for Send, the row whose item is
  open and the rows folded under Open, not now do not swipe at all. The
  row follows the finger, and the word of the choice shows in the gap it
  leaves ("Done" at the left, "Later" at the right), in the muted
  colour until the row has come a third of its width and in the text's
  colour from there. Let go past a third, or with a flick (0.5 px a
  millisecond or more once it has come 40 px; a finger that rested before
  it let go did not flick), and the row slides off and the choice is made
  exactly as a tap on its button makes it (`choose`, then `POST
  /api/home/act`; a left swipe sends Later with `tomorrow`): the row is
  its line with Undo. Until the bot answers, the row stays off and the
  word keeps its place, each row of several swiped one after the other
  (`S.swiped`); a refusal brings the row back and a toast says
  the bot's words. A shorter swipe springs back and sends nothing. After
  a left swipe the line offers Later's other near day beside Undo
  ("Monday", on the days Later has it): a tap takes the choice back and
  makes Later with that day. A drag up or down scrolls the list and never
  swipes (the first move of the touch decides), the 24 px at the screen's
  left edge never start a swipe (the phone's own back swipe is there), a
  tap still opens the row, and the mouse does not swipe. Nothing on the
  bot changes.
- **What a send leaves open says so.** A row a send moved on but did not
  close (one that closes on a submission or an event: `ledger.send_finishes`)
  carries `after` on Home's list, in code's words: "Sent 11:34. Still open:
  due Friday." (`home_screen._after`, from `Hooks.sent`, for a day and a
  half). It takes only mail that is known to have gone out: a Send card's
  record with the `sent` mark (`home_items.sent_of`; the send said so, the
  mail was found in the thread, or the owner pressed Done: I sent it) and
  a scheduled send that Outlook sent (`scheduled_sends.sent_rows`). The
  time is the mail's own where the bot read it, else when it learned of
  the send. A
  draft that was deleted, one that waits for its time and a send with no
  clear answer give no line.
- **Back.** Back in the thread's header, Escape, and the browser's Back
  return the chat pane to the conversation's list as it was; a row tapped
  while another item is open replaces it in the history, so Back goes to
  the list. Back and Escape leave history as the browser's Back does when
  the entry behind is the place the item was opened from (Home beside
  the conversation, Back goes back), so the browser's Back never opens the
  item again. A link to an item (`#/item/<ref>`, a card's pointer, a push)
  opens it this way; a fresh page opens the conversation under it.
- **A phone.** Below 900 px the action list is in the Today tray.
  Selecting an item opens its thread full-screen. Back restores the tray
  and its scroll position. The item composer stays above the keyboard.

### Home items

A tap on an item of Today's list or Done today opens it in its thread
in chat (The action list and the item's thread, above): a quick
briefing at once, then the item's choices (`preprocessor/home_items.py`). Every item Home lists has
a `ref` (its `id`), which these routes take:

| Route | What it does |
|---|---|
| `GET /api/home/item?ref=` | the item: `{ref, kind, label, kept, title, detail, version, row_version, brief, choices, deeper, why?, why_kind?, goto?, pending?}` (`why` and `why_kind`: the reason the list gives beside its title, for an item of the list), and with one list `acts?` (its row's buttons), `note?` and `mail?` (The item unfolded, below); 404 `{ok: false, said}` when Home does not list it now |
| `POST /api/home/act` `{ref, choice, arg?, version?}` | one choice: `{ok, said, undo?, undo_until?, goto?, item?, held?, gone?}` (`held` and `gone`: the item left Home, and the app shows its line alone for a moment); with one list, `note` with the owner's words as `arg` is the note |
| `POST /api/home/undo` `{token}` | takes a Done, No reply needed, Waiting, Later or Not now back while its window runs |
| `POST /api/home/deeper` `{ref}` | starts the deeper briefing (`home_deeper.start`) |

**The quick briefing** is code alone, never a model, from the row, its
thread's record (the local model's brief, never the mail), the owner's
earlier word on the thread (`owner_said`), the reply queue's record and
the request: `what` (what it is and who asked), `asked` (what they ask
for), `due` ("Due tomorrow.", "Overdue since Monday."), `standing` (up to
four lines: how long it waited, the owner's last message, his earlier
word, what Tacitus did, a close it proposed, a meeting asked) and `next`,
what Tacitus would do, picked from the row's type and state ("Draft a
reply with two or three times from your calendar." only when the thread
asks to meet; "Stage the invite for the time they picked." only when its
record carries the one time they took). No line says yes for the owner.
A request that needs work, not only an email (`mail_completion.response_mode`: a submission, a form,
a document; or a row of a deliverable type on the reply list) says what
the work is ("This needs a form filled in, not just a reply.") instead of
offering a short reply. The EA's notes name the owner; on the card a note
speaks to him: the name from user-profile.json becomes "you" and its
verb agrees ("Chris asks" reads "You ask", "Chris's" reads "your"), and a
note that cannot be rewritten cleanly (an unknown verb, a "he" left
behind) is not shown. The stored note never changes. A kept item
(`local`, `facts`) has no briefing: its title is `keep_gate.kept_line`,
and its choices are Open in Outlook, Done and Later (a kept request: Open
it in Action requests), which read nothing of it.

**The choices**, and what each runs (one list off; with it on, the
choices that need no model are on the row, the note takes the place of
Draft, Draft with my words, an answer and Ask, and a meeting thread adds
Reply with times or Send an invite: The item unfolded, below):

| Kind | Choices | Runs |
|---|---|---|
| reply | Draft, Draft with my words, Later, No reply needed, Ask | Draft on the reply card (`_dispatch_reply_draft`; the line is the owner's instruction for this reply alone); its Send card comes to Action requests and `goto` opens the turn's line there. Ask as on an item |
| question (a reply's) | its answers, Other answer, Later, No reply needed, Ask | the Replies card's answer buttons; Ask as on an item, a quiet button under them |
| question (no reply) | Answer, Later, Ask | a new conversation with the owner's answer, sent; Ask as on an item |
| conversation (one list) | Ask, Done | Ask opens the conversation; Done is the thread header's Done, after the Undo window |
| item | Ask, Done, Later: waiting on them, Later | Ask: a new conversation in Ask Tacitus (the row's project room when it has one) that opens with Tacitus's message about the item (the deeper briefing when it is ready, else the quick briefing) and waits for the owner's words; nothing runs until he writes |
| request | its card itself, in the item (A card in its item, below); Open the card (or Open it in its conversation) only for an app that cannot draw the card | nothing: Send and Create stay on the card |
| proposal (one list) | Done, Not done, Ask | the close card's Done (after the Undo window) and Not done |
| which (one list) | its answers | the "Which one was it?" card's pick |
| room | Open a room, Not now | Open a room: the room `open a channel for <project>` opens (`Hooks.room`); Not now: after the Undo window, kept in Home's store for good (A room for a new project, below) |
| closed today | Not done | the web chat's Not done (reopen, then hold); with one list, a row Tacitus closed: the auto-close note's Not done |

Done is the thread header's Done: a row Tacitus proposed is confirmed;
any other closes on the owner's word ("marked done in the web chat") and
gets a line in the missed-closure log, since a closure the owner states is
one the signals missed. No reply needed is the Replies card's (`user_handled`,
the draft deleted, the thread's other reply rows closed, no missed-closure
line: no signal could have known that no reply was wanted). Later snoozes
the row to tomorrow, Monday or a day the owner picks (`ledger.py update
--status snoozed`); Later: waiting on them sets it waiting for five days.
These four answer at once and take the item off Home, and the write waits
30 seconds (`UNDO_S`): Undo in that time leaves the row exactly as it was,
since nothing was written, no mail moved and no draft deleted. After it
Undo says it is too late. The pending choice is kept in Home's store, so
the tick writes it after a restart. An item that changed in the window (a
new message, a close from elsewhere) is not written, and shows again. A
briefing whose pre-send review runs inside the window counts the choice as
written (`briefing_review.hard_checks`, reading Home's store through
`home_items.pending_rows`): the item leaves the post and its draft is
held.

Every choice reads the item again first. The app sends the `version` it
read (a digest of what the briefing and the choices are built from, which
a refreshed record with the same facts, or a day passing, keeps); an item
that changed since, or a choice it no longer offers, is refused in plain
words with the item as it is now. A choice never sends mail, never creates an event and holds
no confirmation token. The item read follows `/api/home` (any device that
reads); a choice and an undo follow Action requests' buttons (never from a
device paired on the relay's origin below "all").

**The deeper briefing** is one hook (`preprocessor/home_deeper.py`:
`state`, `start`, `step`; above). Its next steps come after the code-built
choices, as `step:<id>`, and a step that names one of the choices runs as
that tap. A briefing stored ahead of the tap is kept against the item's
`row_version` (`home_items.row_version`: the row's own fields, its thread
record, the reply queue's record and a close proposal, never the clock),
which the writer computes from the row alone. `ledger.py add` and `update`
tell `home_briefing_queue` of each open row they write (`ledger._row_written`, the modules in
`ledger.ROW_WRITTEN_HOOKS`, each loaded only when its source defines
`row_written`, since the resident's process cannot cache bytecode in the
install tree); a hook that is missing or fails never fails the write.

### A card in its item

An item that waits for a tap on a card (a request: a drafted reply's Send
card, a meeting's Create card, any gated card, and the card of a reply
that turned into its Send card while it was open) shows that card in
place. The person never goes anywhere to send.

- **From its own read.** `GET /api/home/item` carries the request's block
  as `GET /api/requests` gives it (`req`, `home_items.card_of`; an answered
  one in So far today its status line), so the app draws the card from the
  item alone, whatever list of requests it holds; the list's copy counts
  where it is as new or newer (an answer since). A card's change from the
  stream (`card`, `status`, `update`) reaches the open item at once. The
  list is read again after a read that failed and when the stream comes
  back. A card that lives in its conversation (Where you answer: in the
  conversation) shows in its item too, with Open the conversation under it.
- **What it shows**, top to bottom: the email it answers, folded; one line
  on what the card's button does, in that button's word ("Nothing goes out
  until you tap Send.", "Your calendar does not change until you tap
  Create."), and the due date or how long it has waited where the card
  does not say it (never "today"); then the card with its renderer: its
  fields, its whole body (what goes out is what the person reads), the
  attachments line, and its own buttons (Send, Edit, Not needed or
  Cancel) on the card's own route, with the passkey and the confirmation
  as on any card. No line repeats the head or the card, no project line
  (the head's colour tag), and no deeper briefing beside the card.
- **A press.** It keeps Working until the bot's answer. The item keeps its
  place while Tacitus works on the press (Home lists no request at work),
  shows the card's status line, and leaves Home a moment after. A card
  answered here settles everywhere it shows: Home's list, the thread's row
  of a card that lives in its conversation, the list of requests.
- **No card to draw** (a bot from before): Open the card goes to the
  card's thread where it is, which a phone slides up; a link to the card
  while its item is open does the same, never the open item again.

A person never reads card_text's cut marker ("[cut: N more characters]"):
what sits beside a card (a project's name, a line on Home, a status line,
a push) is cut on a word with an ellipsis (`card_text.short`), the app
ends any line it cuts with an ellipsis, and a marker from a cut upstream
reads as one. The marker stays in text a model reads. A project's name too
long for the top row's control or its row in the Projects menu ends in
an ellipsis. Under the item's head (its title and the reason the list gives
beside it, `why`, which the opened item's head shows too, after its
label and in place of the urgency word; an item with none keeps that
word) the quick briefing leaves out what the head says
already, in code (`home_items.under_head`), and the app draws it as it
comes: `what` where the title says
it (a case's name), the due line where the reason names that day ("Due
Friday", "Overdue 2 days"), and how long a reply waited where the reason
says Waiting. A case's count ("3 of 9 letters submitted.") stays: the head
has none. A conversation the item opens (Ask, a note) starts from the
whole briefing.

### Still open

An item Home or a briefing post showed before, with no act and no change
since, is not shown again as new (`item_change.py`). Today keeps it at the
tail of its one list, in the ranking's order, its reason "No change since
you saw it" (never a fold of its own: holding it back would decide for
him; putting it after what is new only orders it), and the post counts
such items in one line ("Still open: N you saw before, with nothing new
since") instead of naming them.

- **A change** is one test (`item_change.changed`), the one the nightly
  reconcile asks before it reads a row again: a ledger event that is work
  on the row (an add, a close, a proposal, a reopen or renewal, a hold or
  its end, an update by the owner, a chat turn, a lane or a detector; never
  bookkeeping: an actor `code:<name>`, the reconcile's own notes, the
  briefing's own reply-queue record), a message on its thread from either
  side, its date coming (the day before its deadline, the deadline, the
  day a snooze or a follow-up ends), or a week gone by. A row whose events
  cannot be read counts as changed.
- **Shown** is a record both owner processes write
  (`<private_dir>/item-showings.json`, under its lock): Today records the
  items of its list each time a device reads it (its zone), and a post
  records its lines and the drafts it staged. An item's `first` is its
  first showing since its last change; showing a still open item again
  leaves its `first`, so a week still brings it back.
- **Home** keeps an item first shown today on the list all day (it is a
  list, not a post); from the next day an unchanged one is Still open.
  A post never repeats what an earlier post or Home showed: the afternoon
  update lists only what is new or changed since the morning.
- **What it applies to**: a reply owed, its question and a to-do, each with
  a ledger row, and a request (a card in Action requests) for a row: new
  while its card is newer than the item's first showing, then as its row.
  A request with no row is always shown. A conversation is Still open once
  the assistant's question in it is older than the wait (above). A "Looks
  done" item is its close question and a case keeps its own dates
  (`quiet_cases`); neither is Still open.
- **A pressed card is an act.** When a request line leaves Home because
  the owner pressed its card (its status line says it was acted on, never
  one that expired or failed), Home records the press in the work record
  as his act on the item (`item_registry.pressed`, act `pressed_card`), so
  the outcomes join sees a Send, Create or Publish card he answered, also
  for a mail thread with no row.
- A Still open row opens its thread like any row. It moves up to its
  ranked place, as new, as soon as it changes.

One item, one place: an item a live card in Action requests carries (a
Send card, a close card, the Replies card, where the card's buttons name
its row or thread) is the card's. Home lists the card, which opens it in
Action requests, and never the item beside it; the briefing names no such
item (`remote_briefing.select_new`, from the card registry,
`web_requests.live_card_keys`), and its drafts section counts the drafts it
staged and points to their Send cards instead of a line for each.

Put off means put off: Later and Later: waiting on them keep the row away
until their day, or sooner when the other side writes on its thread
(`ledger.PARKED`, `ledger.woken_by_mail`; the preprocessor reopens such a
row, `resurrect_due_snoozed`); Not done holds it until new mail, its date
or a week (below). A part of an item stays away while its item does and
comes back with it (`ledger.group_put_off`). A room's Not now is the
owner's word on a project, not on an item, and stands as before.

### Open, not now

Not done means "still open, not now". On a "Looks done" item (Home's row,
the close card, the thread header of its card's thread) it rejects the
proposal as before (`ledger.py reject`: the evidence is vetoed); on a row
Tacitus closed (So far today, the close note, the thread header of a
conversation whose row a signal closed) it opens the row again as
before. Then the row is held (`ledger.py hold`, the owner's processes
alone: `hold` in its metadata with the time and the other side's latest
message then), and the line after the tap is "Not done. Tacitus holds it
for a week, or until something changes."

- **Where it is.** A held row leaves the list at once (the item shows
  its line alone for a moment, as a Done does) and is one line of `held`
  (`home_screen.on_hold`): "Open, not now (N)", folded under the list,
  the one held last first, built in code from the row (no model reads
  anything for it). It is his own word, so Today keeps it put off. A
  conversation about it is not an "Answer needed" item either. A tap on a
  line opens its thread like any item, with its usual choices and two
  lines in its briefing: when the owner set it aside, and what brings it
  back (new mail, its date, both, or only his own work).
- **The briefing holds it too.** `ledger.is_held` is the one predicate:
  Home asks it, and so do the preprocessor (`preprocess.without_held`:
  the ranked `today_top`, `open_obligations`, the reply backlog, the
  "Looks done" proposals, the stale rows and the deadline mail on its
  thread), the remote lane (`remote_briefing._live_row`) and the reply
  queue (`ledger.reply_backlog`); `ledger.py list`, `get` and `search`
  mark a held row `held: true` for the hosted lane, which never briefs one
  (docs/ea/briefing-data.md). No line counts what is held.
- **It comes back on its own** a week after the owner's local day of the
  hold (`ledger.HOLD_WEEK_DAYS`, the next week's look), or sooner when the
  other side writes on its thread
  after the hold began (the thread record's latest inbound, as the reply
  queue reads it, newer than the one recorded at the hold), or its date
  (its deadline, the date its description names, else its thread's) comes
  two days away or passes (`ledger.HOLD_DUE_DAYS`), both read when Home or
  the briefing reads the row. The date counts only when it was more than two
  days after the owner's local day of the hold (`ledger.hold_date_counts`):
  a date already that near, or past, when he tapped Not done was known to
  him and never brings it back; a date moved later to one that was further
  off does. The item's briefing says which of the two can bring it back,
  or that only his own work will. A new close proposal (new evidence) shows it as
  "Looks done" again. It is then back on the list at once, from its
  row, whether or not today's briefing listed it (`home_screen._returned`).
- **The owner brings it back** by working on it: a note (Tell Tacitus), a
  draft, an answer or Ask ends the hold for good (`ledger.py unhold`); Later,
  Later: waiting on them, Done and No reply needed end it with the status
  they write (any `ledger.py update --status`, `--snooze-until` or
  `--follow-up-after` drops the hold). Unfolding it alone does not.
- A kept row is held the same way: the hold records times, never text.
- **The conversation is put aside too.** The thread header's Not done
  holds the conversation's open linked rows the same way, and the
  conversation then waits ("You put this aside for now."), off the Needs
  you list, until the hold ends: the same ends as above, never a new
  message from Tacitus. His own message there is his work on it and ends
  the hold (docs/webchat-state.md, rules 1 and 5a).

### A room for a new project

A room opens by itself for a project made during a chat turn (Rooms,
below). A project made anywhere else (the ea-bot shell, a development
session that starts the resident's Claude, a cron lane, a plugin, a turn
stopped or cut off before its end) has none, so Home asks the owner once
(`preprocessor/room_offers.py`, `home_screen._rooms_left`,
`home_items`):

- **Which projects.** `room_offers.offers`, in code: status `active`,
  horizon `project` (an area or a goal is not asked about), no room in the
  registry (an archived one counts: the owner or the hygiene pass closed
  it), a parent that is in the store and active where it names one, made
  in the last `home.room_offer_days` days (a typed setting, 14 by default;
  0 asks about none), and not one the owner said Not now to. The window
  keeps the first day honest: a store holds older projects the owner runs
  without a room on purpose, and Home never lists them in a flood; an
  offer he leaves alone goes once the project is no longer new. Home reads
  the projects (`Home.new_projects`) only where the install opens rooms
  (the front end's `rooms_on`, the bot's `_rooms_on`): in the assistant
  mode there is no offer.
- **What Home shows.** One item per project in Today's list, kind `room`,
  ref `room:<project id>`: the label "New project", the project's name as
  its title (cut on a word at 60 characters), "Open a room for it?" under
  it, and with one list two buttons on its row: Open a room and Not now
  (without one list they are its choices). Calm, one minute
  (`home.minutes.room`), a tap: it ranks with the questions and stays on
  the short list after work. Unfolded, its quick briefing says it is a new
  project with no room, when it was added, and what a room is; no deeper
  briefing, no note box, and no model is asked.
- **Open a room** runs the bot's `Hooks.room` (`_home_room`), the same
  path as `open a channel for <project>` (`_open_project_channel`), by the
  project's own id: the room is made, registered and gets its opening
  pack, as from the chat; nothing is posted in Ask Tacitus or Action
  requests, and no mail leaves. Room openings run one at a time
  (`_one_room_at_a_time`), so two taps (two devices), or a tap as a turn
  ends, make one room; the later one says "<name> has a room already."
  The answer is "Opened a room for <name>. It is in your list of rooms."
  with `gone`: the item shows that line alone for a moment, then leaves
  Home, and the room's `channel` event puts it in the menu.
- **Not now** waits for its Undo like a Done ("Not now. Tacitus will not
  ask about this project again."), then is written to Home's own store
  (`Home.room_not_now`, `room-offers` in the web chat's store, owner-side)
  and kept for good. The work record keeps both choices with the project
  (`item_work`, acts `opened_room` and `not_now`). A turn that made the
  project and ends after the Not now is written opens no room for it.
- **A room that comes another way** (the chat command, the after-turn
  hook, the picker, a staged `pending-channel.json`) tells Home at once
  (`_home_rooms_changed`), and the offer is gone on the next read; one
  registered by hand goes with Home's next tick.
- **Other devices.** The item reads like any Home item; its buttons follow
  Action requests' rule: a device paired on the relay's origin below
  "all" sees them locked, and the route refuses it.

### The item unfolded (one list)

With one list on, a Home item's thread (The action list and the item's
thread) has these parts, top to bottom, and its row in Today keeps the
buttons that need no model.

- **The row.** The item's choices that act with no model are on its row,
  folded or not, in this order: Done, Not done (a close proposal), Later
  (its days open under the row), Later: waiting on them, No reply needed
  (`home_items.ACT_IDS`, on the kinds in `ROW_KINDS`: a reply, a question,
  a to-do, a close proposal, a conversation that needs the owner). Home's
  list carries them (`acts` on each item of `/api/home`, `row_acts`); the
  opened item carries its own (`acts`) and draws them above its other
  choices, and the open item's row hides its menu. A reply and a question
  take Done too: the owner answered it himself, where Tacitus did not see
  (it closes the row and logs the missed closure, as a to-do's Done does).
  No button on the row starts a
  model turn: Draft, Draft with my words, an answer and Ask are gone from
  it, and so are the deeper briefing's Ask (`continue`) and its steps
  that would start one. A press works as before (its Undo, its line under
  the row).
- **A meeting thread's fixed note.** Two sentences the owner typed again
  and again are buttons in the opened item, on a row of their own under
  what Tacitus has and above the note box, never on the folded row
  (`home_items.meeting_tap`, the choices `times` and `invite`). Reply
  with times shows where the thread's record asks to meet (its latest
  message from them is a `request`, `proposes-times` or `reschedule`);
  Send an invite where it carries the one time they took (a
  `confirmation` with one dated time still ahead,
  `home_items.agreed_time`). Only on an open reply, a question with a
  reply behind it, or a to-do with a mail thread; never on a kept item,
  a thread the owner answered since, a draft that waits for his Send, a
  row that waits on them, while a note's turn runs on the item, or for a
  day after that tap's own turn answered (a failed one shows it again).
  A tap is a note with code's words (`Hooks.tap`, the bot's `_home_tap`):
  "Reply with two or three times." or "Send an invite for the time they
  picked." goes to the item's one conversation marked as a tap's
  (`web_message(tap=True)`, never his typed words), and one turn runs
  there with a direction code writes. Reply with times: the reply-all
  draft offers two or three times that `scheduling_engine.py
  propose-meeting` returned, or one of theirs that `validate-draft` finds
  free, never a time no solver call returned (the draft gate refuses a
  time that is not free); its Send card comes as any draft's. Send an
  invite: the turn checks the time in the thread and on the calendar and
  writes `pending-event.json`, so the Create card comes; it never creates
  the event and writes no email. The item shows the turn as a note's
  ("You tapped: ...", Tacitus working, its answer or its Send card). At
  most one of the two shows, so with the row's at most three buttons no
  row of an item holds more than three.
- **The mail.** The message that started the item (`mail`: `label`,
  `text`, `cut`), folded as a Send card folds its quoted thread. It is
  the row's source message where its thread holds it, else the newest
  message from someone else (`home_items.pick_mail`), each message's own
  text without the quoted history, at most `MAIL_MAX` characters. It is
  read when the item opens (`GET /api/home/item`, `Home.mail` through the
  bot's `Hooks.mail`: `graph_actions.py get-conversation` as the owner,
  the same read and the same rules as the Send card's quoted thread, kept
  five minutes), never for Home's list. It follows the Send card's rule
  for kept and sealed mail: the card shows the draft's quoted thread from
  the bot's own live read, never the mediator's sealed view or a local
  record, at every keep level, on the owner's network and through the
  relay alike, and puts it in nothing a model reads. So does the item: a
  kept item shows its mail as an open one does, and the mail goes into
  neither the deeper briefing's packet nor a note's turn. Python alone,
  no model. An item with no mail thread (a row from chat, a case, a
  conversation) has no mail part; a Gmail thread has none yet.
- **What Tacitus has.** The quick briefing and the deeper briefing, as
  before (below).
- **The note.** One box, "Tell Tacitus what to do", and one filled button,
  Tell Tacitus (`note`: `open`, `chips`, `last`). The owner's words go to the
  item's one conversation as his own message (a new one opens with
  Tacitus's line about the item), and one turn reads them with the item's
  context (`Hooks.note`, the bot's `_home_note`): a question gets an
  answer and no draft; a direction gets the draft (its Send card in
  Action requests, as any draft's); both get both. The model decides from
  his words; no code sorts them. A note that says only that no reply is
  needed is No reply needed (with its Undo), never a turn. An empty note
  cannot be sent, and a note while the last one is worked on is refused.
  Quick answers are chips above the box: a reply's Yes and No, a
  question's own picks, and the words of a deeper step that would start
  a turn. A chip replaces what the box holds and puts the cursor at its
  end; it never acts. A kept item takes a note too, and what goes with it
  is code's fixed words alone: its message is the owner's words, its new
  conversation's first line is the kept line (`keep_gate.kept_line`: at
  `local` the date, at `facts` also the sender and subject from the
  headers) and its ledger id, and its turn's prompt names it by that line
  and its ids, never by its row's words or the owner's earlier word on
  the thread; the turn reads the mail through `mail_actions.py`, which
  gives the level's record (`remote_record`), never the text, or the full
  text when `chat_reads` is `full`. Its
  conversation never opens in a room, and its quick answers are Yes and
  No alone (a question's own picks are words from its mail).
- **The result, where he pressed.** The bot keeps each note's turn
  (owner-private `home-notes.json`; `Hooks.notes`): working while it runs,
  then answered (its answer, cut at 1,500 characters), drafted (its Send
  card, which takes the item's place as before) or failed (why), for a
  day. The item shows "You asked: ...", then "Tacitus is working on it.",
  then the answer or "A draft is ready." with the way to its Send card,
  and Open the conversation; its line on Home says "Tacitus is working on
  your note." and then "Tacitus answered your note.". The bot tells the
  apps when the turn starts and ends (`home` and `home-item` events).

With one list off, an item opens as before: no row buttons, no mail, no
note, and Draft, Draft with my words and Ask in its choices.

**In the app.** A tap or Enter on an item opens it in its thread on the
right (The action list and the item's thread), one at a time. The card shows, in this order: the quick briefing
(`what`, `asked`, `due`, `standing` as a list, `next`); the deeper
briefing when it was there and current as the card opened (its text,
folded past a few lines behind Show more, then its next steps as
buttons (a step that opens a page, a case's portal, is a link that posts
nothing; one with `confirm` asks first; one with `input: "date"` asks for
the day), and the model that wrote it only where Settings shows agent and
model details); the item's own choices (a choice that only leads
somewhere the item names, Open it in Action requests or Open in Outlook,
is a link to `goto`; a question with answers draws them with the decision
control of Action requests); the line or the days a choice asks for (Draft
with my words: one line and Draft; Later: its `options`, Pick a
date the day control of Action requests within `min` and `max`; a choice
with `input: "date"` the same control at its `proposed` day); and the
bot's line. The page asks for the deeper briefing (`POST
/api/home/deeper`) only on an open, and only when the item says `none`,
`failed` or `stale`; meanwhile the card shows "Reading the messages..."
(under the old text of a stale one, with no steps) and reads the item
again on its `home-item` event and on the way back to Home. A briefing
that comes after the card opened goes below everything the owner could
tap, so nothing under a thumb moves; the next open shows it above the
choices. A draft (Draft, Draft with my words, an answer, a
step that drafts) keeps the owner on Home: the card shows the bot's line
with a link to the line in Action requests where the Send card comes; a
choice that opens a conversation goes there with the bot's line as a
toast. Done, No reply needed, Waiting and Later show the bot's line and Undo
with the seconds left of the bot's window (`undo_until`), and the item
keeps its place until then, though Home read again no longer lists it.
An error is the bot's plain words in the card. A device that may not
press card buttons sees the choices and steps disabled, with Action
requests' line. Home drawn again (a `home` event, a read every five
minutes) keeps the open card's block itself, so a choice made, words
typed and the focus stay, and the card draws again its line and only the
parts whose data changed; Action requests keeps its open block the same way while
its request has not changed. Every redraw of a list (a conversation, its
rows, Home, an open item) keeps what a person is using: the message that
holds the focused field, or a card on its way, stays the same element
while it is unchanged, and a field drawn anew (its card changed) gets its
words, its cursor and the focus back, found by its message or item and its
own name; an open day control keeps itself by place.

A press on what a tap acts on (`PRESS.of` in `app.js`: a button, a link, a
field, a row of Find, of the Projects menu or of the conversations)
holds what would draw it again: the answers of calls, the stream's events
and the timers that draw a list, a card or an item wait until the click
has run. The events are then taken in the order they came; the work an
answer brings goes on after them. A browser drops the click of what is
replaced between finger down and finger up, so a tap on Send would
otherwise do nothing when news came in that moment. A press that ends with
no click (a scroll, a finger that slid off) lets the news draw at once or
0.4 s later, and a press whose end the page never hears of after 3 s.

### The commute

The owner has about fifteen minutes on his way in each workday morning in
which he can talk and not type. The commute uses that time for work: Home
offers a few pieces of work that a spoken conversation can finish, he
copies one as text into the Claude app (Copy for Claude), talks it
through there by voice, and pastes Claude's work order back into
Tacitus, which then does the work. Nothing is sent, approved, uploaded or
submitted from a work order: those stay his taps.

The conversation is with a coworker who has read the items: for each one
Claude says what is open, gives its own read where the facts support
one, and asks what he decides and why. It records his decisions and his
reasons, never wording: Claude never writes or reads out a draft, never
reads mail back to him and never asks him to approve one. The writer
words the drafts afterwards, from his decisions.

What gets offered (`preprocessor/commute.py`, code only, no model): his
points for letters he said yes to and that have no draft yet, the open
questions on a letter, answers people wait for (a new request's yes or
no, a case's question, a reply with offered answers), a document to talk
through (a review asked of him, with the document on this machine), the
line a reply needs when Tacitus cannot write it alone, a plan for
something dated in the next month or for a project with no next action,
and things he keeps moving or leaving on Home. Each choice is one kind of
work, about fifteen minutes of it (a document is one choice on its own,
about ten), at most one plan per project, three choices a morning. An
item passed over three times rests for two weeks. What it learns from
what he picks and finishes changes how often each kind comes first; a
weight he sets himself is never moved.

Left out, from typed fields only: a reply its gate held for money, a
contract or a legal matter (the reply record's `rail`, `money`); for the
reply kinds, a thread where nothing can be answered yet (the local
model's record of the newest message says it asks nothing of him, he
waits on them, or it needs no reply and nothing else); a review with no
document on this machine. The `rail` is kept on a decision the briefing
records from now on; a decision recorded earlier carries none until new
mail comes on its thread.

When and how much are his settings (`preferences.py settings`, the
`commute.*` keys): the days (Monday to Friday), the morning window (from
05:00, until 11:00, never after noon), the minutes of a commute and of
each kind, how many choices, the planning window and the rest rule, how
many minutes before the window the pick and its texts are made
(`commute.ready_before`, none by default) and how often a ready text is
checked against its work (`commute.check_minutes`, 2).

The switch is the web block's `home.commute` (in chat.json, set by hand
and read again at each Home tick, so a change needs no restart; Settings
keeps it and never shows it): `off` (the default) runs nothing but, once
a day, the sweep of texts below; `shadow` picks once a morning, after the
morning briefing arrived, and writes only hashed keys, kinds and scores to
`<private dir>/commute/shadow.jsonl`, for the owner to judge with
`commute.py show` before he turns it on; `on` also keeps the day's
choices, makes their texts ahead and shows the card.

The commute needs Claude. While Claude is not set up on the computer,
Home shows nothing for it, whatever the switch says; it comes back by
itself when Claude is set up. The answer is the one a conversation's
Claude button uses (`/api/me`'s `claude`), so with no record of what is
set up, the card stays unless the computer shows only another AI. In that
time the commute is as with `off`: no pick, no text made, no model call,
no For my commute on an opened item. `commute.py show` says why. A work
order from an earlier commute is still carried out: with the switch `on`,
each Home tick starts its queued item turns and ends one a restart cut
short, so its summary comes.

The text. Code builds each choice's text (`commute.prepare`), plain text
within 4,000 characters, for a paste and a voice talk: about 650 words,
room for five short items or one document beside the rules and the work
order's shape. In order: the rules for Claude; the work order's shape,
before the items, so a paste cut short still has it; then the items. Per
item: what it is and from whom with its date, the ask as the owner's own
model read it, the choices when the ask has them, and what Tacitus does
not know; a letter's places, notes and form questions; a project's next
action. An item to plan, and one he keeps moving, also carries its
background, so the talk can cover it whole: what Tacitus noted on its
row, then its project (what it is, who is on it by name and role, the
decisions that say most about the item, and what else is open on it in
Home's words). The decisions are picked by structure: one that names the
item's row, then the one made with the row, then the newest; they go
only where the item reads at full. Never a mail's text, a link, a path,
an attached file's text or a draft's words.

A plan carries a reading in place of its raw notes, where its notes may
leave the machine (the item at full, or `handoff_reads` at `full`; a
project's own plan always): where it stands, the facts that bear on it,
and what is left to decide, each with the fact from the notes that helps.
The owner's local model makes it on this machine before the text is
built (`make_plan_reading`), from the row's notes, the notes files they
name in the assistant's own folders, and the project's summary, people,
other open items and journal (every kind of entry, the newest 40). The
reading is kept for the item as it is now and for that day, since the
journal moves without the item. With no local model, or a call that
fails, the text carries the notes as above.

Two texts. With the `commute.texts` setting at 2 ("copy my commute as
two texts") a choice is copied in two steps, each text within 4,000
characters: first how to run the talk with the work order's shape, which
tells Claude to say only "Ready for the notes." until they come; then the
notes on the items, which so have the whole bound to themselves. The
card's Copy for Claude copies the first and says "Copied. Paste it into
Claude, then come back for the notes."; the card then shows Copy the
notes (`next` in the card's JSON, with its own `copied` words) above
Copy part 1 again. Both texts leave the web store with the window. The
default is 1. Each item is read at its keep level (item_context's
`commute` purpose, the view of a lane on its own), or at full with the
owner-side `handoff_reads` at `full` (his choice for his own install;
remote-llm.json); a kept item is named in fixed words. Past the budget it
sheds the background a level at a time, then the optional lines, then the
last items (they move to another day). The rules tell Claude that it
hears the owner through speech to text, so a name that sounds like one
in the notes is that name; and that the talk may go on after the work
order, to the other open work the text names and then to what is on his
mind, with what he wants kept added to OPEN and the work order written
again. The summary of a work order shows each OPEN line whole, up to 320
characters.

A document to talk through carries its reading instead: what it is and
claims, its main parts, and its open points, the author's own doubts and
asks first, then the gaps a careful reader finds, each with what the
document offers on it. The owner's local model (remote-llm.json) makes
it on this machine before the text is built, from the thread's own
messages and its documents read whole (the owner's own read of the
thread, its files through doc_text); a reading is kept for the item as
it is now and made again when its thread changes. Only an item at full
(or with `handoff_reads` at `full`) gets one: below full its files stay
on the machine, and the text says it cannot be talked through by voice.
With no local model, or a reading that failed (tried again after half an
hour), the item keeps the short form and says the document was not read.

The text goes into the web store under a random id that starts with
`owner-`: only a request that may act on a card gets it (`GET
/api/files/{id}` answers 403 to a device paired on the relay's origin or
the hosted copy below "all", whose code the bot does not serve). Its
rules tell Claude how to run a spoken conversation on a commute (short
turns, one question at a time, nothing that needs the screen, the open
question and a read of its own first, the decision said back in a
sentence) and the exact work order to end with, written from what was
said even when only some items were reached, with the commute's id and a
code only Tacitus's record holds.

Made ahead. A document's reading takes the local model a minute or more,
and on an iPhone a copy must start inside the tap, so the texts are made
before he looks (`commute.ready`, in the bot, from Home's tick, on a
thread of its own): right after the morning's pick, each choice's
readings and then its text. Until he copies one or says Not today, the
tick checks the texts against their work every `commute.check_minutes`.
The check first reads, by key in one read-only pass, a stamp of each
text's rows (status, last change and the metadata where the newest mail
on the thread, his holds and his answers live), cases (state, decision,
newest event, places and answered questions) and projects (next action,
newest decision): a few milliseconds on a ledger of thousands of rows.
Only a text whose stamp moved, or whose document still waits for its
reading, reads the whole picture, where each item carries a version (its
state and step, its words and dates, its documents, its case and letter,
and per row its status, its last change and the newest mail on its
thread, and a document's reading once made), and a text whose items
changed is taken off the card and out of the web store at once and made
again; an item that is no longer its choice's work (done, answered, now
a tap, its kind changed) leaves the choice, which keeps its other items,
their labels and a line that counts them; a choice left with nothing
leaves the card, and the others keep their numbers. If his tap finds no
text ready, the server call makes it then from what is there, never
waiting on a model (`POST /api/home/commute` with `{"act": "prepare",
"batch": n}`; a text made meanwhile for the same work is the one he
gets), and the answer carries its id, name, type and size. Every text
leaves the web store once its window closes (any earlier day's at the
next tick), the copied one too.

The card. Home's payload carries it as `commute`, ready to draw
(`commute.card`; `GET /api/home/commute` answers the same), folded to its
one line under the list, so the list comes first (The action list and the
item's thread). It shows on
his days inside the window, on a normal day (never on a trip or a
vacation), and not after Not today; the
hours before his work day begins are when it is meant for. A device that
may not open its text gets none. Each choice is one line with "Copy for
Claude": the app fetches the text when the card draws and writes it to
the clipboard inside the tap; with no text ready the tap shows "Getting
it ready. This takes a few seconds." and the copy, begun inside the same
tap, waits on the text being made (a clipboard item that holds a
promise). Once the copy went through the app says "Copied. Open Claude,
paste it, then start voice." and records the start (`{"act": "start"}`,
sent so it ends though the page goes); a start that comes twice changes
nothing the second time. Where the phone refuses the copy, a sheet shows
the text selected, with Copy (a tap of its own) and Close, and the words
"Your phone did not let Tacitus copy it. Tap Copy, or hold on the text
and copy it." `{"act": "not_today"}` hides the card for the day. Once he
copied one the card says "On your commute: <the line>", "Open Claude,
paste it, then start voice." and "When you arrive, copy Claude's work
order and paste it into Ask Tacitus.", with Copy again, then "Tacitus has
your work order. It is working on it." and "Tacitus did the work from
your commute." as the order comes back and is done; it leaves with the
window. Both acts follow the rule of a choice on Home: never from a
device paired on the relay's origin below "all". The text is offered as
a copy only, not as a share of text to another app: one plain action, and
the paste shows him what Claude got.

The way back. He pastes the work order into any conversation. Code reads
it (`preprocessor/commute_order.py`), strictly: the id and code must
match a commute Tacitus prepared in the last week and did not carry out
already; anything it cannot place, an unknown item, or a word like send
or approve is listed back to him and not done. The text itself pasted
back (the clipboard still holds it when he forgot to copy Claude's
order) is known by its first words, or by its shape left unfilled, and
refused with a plain line; the commute waits for the real order. Per
item it reads his
DECISION and WHY, the DO word, and the lists a kind needs: ANSWERS,
TO-DOS, FOR THE LETTER (a letter's content is his own stories: his
points and stories, as facts), POINTS (a document's open point, his
decision and his reason) and FEEDBACK (his decisions for the author, as
points); OPEN for what is still open. The decision is what the draft
says (the writer's SAY); the reason guides it and is not stated in it
unless the decision says so (KNOW). An order may hold only some items:
those it holds are done, and the summary names the rest, which stay on
his list. An order in the earlier shape still reads: its letter points
go to the letter, its AVOID with the item, and wording for a reply is
listed back unused. Then:

| The order says | What Tacitus does | When |
|---|---|---|
| draft (a letter) | his yes if still needed, the form answers, his points and stories as the letter's notes with his reason as what guides it, the writer, the check and the PDF | at once, one turn in the letter's conversation |
| draft or answer (a reply, a document) | the reply's draft from his decision and feedback, with its Send card | at once, in the item's conversation |
| yes, answer (a case) | his yes and the answers recorded | at once |
| pass to someone | a draft that passes it on, with its Send card | at once |
| to-dos, next action, a decision | added to his list, set on the project, noted on the project with his reason | at once, by code |
| wait until a date | waiting on them until then | at once, by code |
| done, no reply | a "looks done" on Home for his tap | waits for his tap |
| decline | the letter's or case's No on Home | waits for his tap |

One message reports it all in the conversation where he pasted it, once
the item turns end: "From your commute: 2 letters drafted, 1 answer ready
to send, 3 to-dos added and 1 waits for your OK.", the lines that wait,
anything not done, the items not in the work order, and "Nothing was
sent."

From the command line, as the owner: `commute.py show` prints today's
choices with their titles, `commute.py brief --batch N --out <file>`
writes choice N's text (a document's reading made first), `commute.py
run-order --file <order>` prints what each line of an order would do
(`--apply` carries it out; its item turns start at the bot's next Home
tick while the switch is `on`), `commute.py mark --key <item key>` puts an
item on the next commute (the mark goes once its item went out in a text
he copied, or at a morning's pick once the item closed or is no longer
commute work), and `commute.py report` counts the shadow.

## Home beside the conversation

The app's one screen: Home, with the one conversation with the assistant
beside it. Nothing else is a place. The old left menu (Recent, Ask
Tacitus, Action requests, More with Scheduling and Mail digests, Rooms,
Archived, Needs you, Mark all as read, the menu's width, the phone's bar
of tabs) is gone; what each held lives on Home or in the conversation
(below). No stored history moved: the channels, their threads, the
sessions and the store are as they were, and only the app draws them
differently.

**The screen.** Chat opens first, with nothing above the conversation.
On desktop Today is a slim column on the right: the forecast line where
weather is on, the count line, then its one
list, a row a card that waits for a tap among the rest in the ranking's
order ("A card waits for your tap"), then the parts folded to a line
each (Home, The app).

**Names and the way back.** The window's title names the place on show,
then the app: "Chat · Tacitus", "<project> · Tacitus", a thread's or an
item's title. The top row's control names the list on show:
Everything for the main conversation, a project's name with a square
in its colour, or another place's own name (Scheduling, Mail digests,
Action requests). From a project's list, a digest or another place,
the control opens the Projects menu, whose first row, Everything, goes
to the main conversation; so does Escape with a keyboard. An item's
Back names where it goes: Chat, or Today when a
phone opened it from the tray. Today uses 30% of the width, at least
300 px (a row's title and its reason fit) and at most 400 px (it does
not grow on a wide window); chat takes the rest. A phone on its side
gives it 33%, from 280 to 320 px. The split never moves to a fold: the
folded phone's open screen is one surface with no gap, so on it and on a
window spanned over two screens chat simply takes the width, wherever
the hinge falls.

On screens below 900 px, chat and its composer fill the screen. One
line sits directly above the composer, as wide as the screen, with a
hairline over it: the count in its badge, then "wait on you" ("3 wait on
you", "1 waits on you"), and a caret at the right. With nothing waiting
it says "Nothing waits on you" in the muted colour, with no badge; until
Today is read it says "Today". It is the one control that opens Today
there: tap it or pull it up to open the tray. The top bar has no Today
button. The keyboard up, an item open, or a conversation open hides the
line (An open conversation on a phone, below). Close the tray
with its close
button, Escape, a tap outside, or a drag down. A row
opens its item thread in chat. Back in that thread returns to Today at
the previous scroll position. Closing the tray reveals the conversation
and its unsent draft. Links to Home and its briefings open Today.

**The tray follows the finger** (`trayPull` in app.js). While a finger
pulls the line up, the tray's top edge is under the finger and the dim
deepens with it. Let go, the tray opens when a quarter of its height
shows, or with a flick up, and falls back otherwise. A drag down that
starts on the tray's head, or on its list while the list is at its top,
moves the tray with the finger the same way: it closes past a quarter of
its height or with a flick down, and goes back up otherwise. A list that
is scrolled scrolls. A flick is the finger's speed as it lifts (0.3 px a
millisecond or more); a finger that rested before it let go did not
flick. A tap on the line, the close button, a tap on the dim, Escape and
a route change move the tray in or out in 0.3 s with the app's easing
(`--ease`), and so does the end of a pull or a drag, from where the
finger left it. The tray's state changes at once (a closed tray is
closed while it slides out, and takes no tap); only the picture takes
the 0.3 s. The touch that opens the tray never closes it. With reduced
motion nothing slides: a tap or a pull opens the whole tray at once, and
it closes at once. The slide is the stylesheet's (`@starting-style` on
the way in, a transition of `overlay` and `display` on the way out): a
browser without the first opens the tray at once, and one without
`overlay` drops the dim at once while the tray slides out.

**A phone on its side.** A screen 760 to 899 px wide and wider than tall
(`body.side`: a phone turned, the folded phone open in landscape as an
app at 867 px) keeps Today beside chat, as a computer does, with no
line and no tray. Turned upright, Today goes back into the tray.

**A short screen.** A phone on its side below 760 px (the folded phone
closed, in landscape) uses the Today tray and its line, so chat keeps
the width. With the
keyboard up, the chat composer sits at the foot of the visible viewport;
an open conversation keeps its one-row header and a list has none. The Today tray and dialogs fit in
the space the keyboard leaves. Below 560 px, a topic's Claude and Done
buttons return when the keyboard goes down. With the keyboard up the
top row is hidden, so the project is changed with the keyboard down.

**One top row.** The top bar is one row at every width
(`renderChannels`, `talkHead`): the control at its left, then Find or
ask, the light and Settings. The control is a button that names the
list on show: Everything, or the picked project with a square in its
colour, or another place's own name; in an open conversation it names
the list Back opens. A caret follows the name, and one dot when there
is a new message elsewhere (with a project picked: in Everything
outside it; with Everything picked: in a conversation below the rows
read). The dot carries no number (One number). Its label says it:
"Project: Everything", "Project: Ocean sensors paper, new messages". A
press, Enter or Space opens the Projects menu (below). With no project,
none archived and no way to make one (the assistant mode with no room),
and Everything on show, there is nothing to pick: the control says
Everything, shows no caret and cannot be pressed. A project picked,
Home narrows to it and its own conversation goes beside Home; the top
row takes the project's colour under it. Everything
is the default and lists the threads of every conversation (Everything,
below). Picked, a project's Home is its name in its colour, what is left
for the owner in it, what waits for later and what got done in it today;
anything overdue elsewhere shows under every project, in a list of its own
(Overdue elsewhere) under the project's, and a line says how many things
wait outside the project, with Show everything, so a project never
hides work. One rule says
what waits in a project (`waitingIn`: Home's items whose project is the
room's, `inLens`), so the counts agree: the project's list on its Home
and its row in the Projects menu count the same items, the menu's
Everything row counts all of them, and the project's Home line counts
the rest (`waitingOut`). A project room shows its
project's name (the store's, "Ocean sensors paper") wherever the app
names it: the control, the box ("Message
<project>"), the move offer, the Projects menu and Find, which finds
it by either name; a room with no project shows its own name with no
`ea-`. A rename in its options is the project's rename too (the bot's
`project_rename`), so the control and the menu take the typed name at once, and a new
room takes its project's name once the bot has bound it (the app
reads the channels again 3 and 15 seconds after the room's `channel`
event, which carries no project). A request and a conversation in a room
carry that project's name as their `project` too. An item is a project's when its
`project` names the room's project (the room's row carries
`project: {"id", "name", "status", "domain"}`, the host's `room_projects`,
`preprocessor/web_rooms.py`, as `briefing_rooms.rooms` counts a room: bound
in the registry and named the same in the owner's record) or the room's
own name, or when it is one of the room's own topics. Home's items carry
the project their row or mail thread is filed under
(`home_screen._filed`, as a request's block reads it). The Projects menu
lists every project, open and archived, with New project; the ⋯ on a
project's row opens its options: the grid of colours, Rename, Mute,
Archive after one question, and Bring back for an archived one (`PATCH`
and the archive routes, as before). A colour has no menu of its own: a
right-click or a long press opens nothing.

**The Projects menu** (`openExplorer`). The control opens it: the one
modal dialog "Projects", a panel under the control from 601 px wide
and a sheet docked at the foot on a phone, which a tap on the dim, a
swipe down, Close or Escape closes; the focus then goes back to the
control, also after a row's options or New project, which replace the
menu. With a mouse or a keyboard its search field has the focus and
narrows the rows by either name of a project; on a touch screen the
focus is on Close, so no keyboard rises until the field is tapped, and a
tap on a filter leaves the field alone.
Filters by the store's status
(`project_store`'s `active`, `dormant`, `closed`, `completed`, on the
room's `project` as `status`): Open (the default: not put away), Dormant, Closed
(closed and completed) and Archived (the rooms put away), each with its
count, a filter with none left out; with every project open there are
no filters. The first row is Everything, with the number of all that
waits on the owner and a dot for a new message in its list; it has no
pin and no options. Then a row per project: its colour, its
name, a dot for a new message (none for a muted one), when it last
moved, the number of what waits on the owner there, a pin (☆, ★ pinned:
"Pin <name> to the top of the list", "Unpin <name>"; `PATCH
/api/channels/{id}` with `{"pinned"}`, kept on the room's row where its
colour is, sent as a `channel` event; the focus stays on the row's pin
when the rows are drawn again) and its options (⋯). A name too long for
its row ends in an ellipsis and carries the whole of it as its `title`,
as the control's does. The row of
the list on show is marked (`aria-current`) and tinted with its colour
(Everything's, which has none, takes the wash), the cursor starts on it
and a long list opens with it in view. With a mouse the row under the
pointer takes the wash. Pinned ones first, then waiting ones, then
the most recent; grouped by the store's
domain (`domain`) when the rows use more than one, the ones with none
last as Other, a pinned one first in its group. A tap or Enter picks the row (Home narrows, the
conversation switches) and closes the menu; the arrows move; Escape
closes, with words in the field too. New project is at its foot, and
with no way to make a project the menu has no foot. An open menu is drawn again when a
project changes (a `channel` event), not at each new message.

In Everything, the tag beside the composer opens the same picker to
choose a project for the current draft. The list stays on Everything
while you write. Sending starts a new conversation in the chosen
project, with the draft's attachments, and opens that project's list.
No project clears the choice. Draft text keeps its choice across reloads.

**A project's own conversation is its room.** The room (kind `room`) is
the project's one conversation: its own long-lived session, its
registry row (`ea_channels.py`), its project pack and its room slices,
unchanged. Each turn there loads the project's context as a room's turn
always has: the message reaches the bot prefixed with the room and its
project (`[From the private #<room> channel, scoped to project
'<id>' ...]`, ea-chat-bot's room scope); that prefix names the project's
id, which the pack match (`_project_pack_for` in
`preprocessor/chatbot/turn_prompt.py`, `project_store.match_projects` at a
score of 3) takes as a deliberate signal, so the turn starts with
the project's pack (PROJECT CONTEXT); every topic in the room is bound to
the room's specialist session (`_bind_room_session`, model and effort
`room_specialist`, rotated when its transcript grows,
`_maybe_rotate_room_session`); a ledger row the turn adds is filed under
the project (`_room_env`, `preprocessor/chatbot/turns.py`); the inbox scan lists the project's replies; and
the reply check reads a status claim back once. The new layout changes
none of this. `#tmp-<id>` rooms (a mirrored session) are rooms too: they
get a colour and a conversation like any project, archived rooms sit in
the Projects menu's Archived, and a room's rename and colour are its options'.

**Threads.** A conversation (the EA channel's, a project's room,
Scheduling's, the digests') is a channel of threads, as Slack's. Its
pane shows each stored thread once, as its first message, oldest at the
top and the newest by the box (`drawRows`, by the first message's time).
Under each is its reply line (`threadRow`): its mark (Needs you, Working,
Waiting, Done; a shelved one with its age), how many replies, who wrote
last and when, one line of the newest reply, a Draft mark and how many
are new ("3 new"). A card in the thread that waits for a tap (a Send, a Create, a
question) shows whole on the row with its buttons, on its own route, so
nothing that needs the owner hides inside a thread; answered, it leaves
the row (each row of `GET /api/channels/{ch}/threads` carries `last`, the
newest reply, and `cards`, the cards that wait: `WebStore.threads`). A
thread the owner named carries the name over its row. A tap on a row or
its reply line opens the thread in the same pane (`#/<place>/<thread>`):
its header is one row at every width, with Back (an arrow alone, whose
label says where it goes: "Back to Everything", "Back to <project>"),
the thread's project when it was opened from Everything, the thread's
title on one line, Claude (while Claude is set up on the computer) and
Done; and its own box, which replies in it. The channel's box starts a new
top-level message, a stored thread of its own; the channel stays on show
with the new row at its foot, where the reply line shows the answer
coming. There is no New topic and no Earlier: the channel's scroll is the
history. Show earlier at the top, or the scroll reaching it, reads the
threads before (50 at a time), the rows on screen kept where they were.
A list has no header of its own (the top row's control names it) and no
filter of its own: Find or ask searches everything, every place at once,
and shows five of each kind (30 under one kind). A
reply in an old thread moves no row: the row stays at its first
message's time, and its line and count change. A row whole on screen (a
thread with no replies) is read once seen; a thread with replies is read
when it is opened. A link to a thread (a notification, a card's pointer,
a Home item, Find, `#/<place>/<thread>/<message>`) opens that thread
over its channel; an older app's `#/<place>/+` opens the channel. A Home
item's Ask, an example in the welcome and Find or ask's last row put
their words in the channel's box. Nothing stored moved: the threads are
the store's, as they were.

The thread opens in the conversation's pane at every width. The owner's
window (about 1187px) splits Home and the conversation at its centre, so a
third pane would leave each under 400px; at 1440px a thread beside the
channel would give each about 440px beside Home. One pane keeps one box
on screen, so where a message goes is never in doubt.

**An open conversation on a phone** (any touch screen where Today is a
tray: under 900 px and not a phone on its side) takes the whole screen, as
an item's thread does (`shape`, `body.talk-full`): one row, its own header,
and no top row, no line for Today and no install line over it. Back
returns to the list, where the top row (the control, Find or ask, the
light, Settings) and the lines are. A link to Home and a notification
still bring Today over an open conversation. On a computer, at every
width of its window, and on a phone on its side, the top row and the line
for Today stay above the conversation's header.

**Everything.** With Everything picked, the conversation beside Home is
one list of the threads of every conversation the owner has, so a thread
he wrote in an hour ago in a project is there, under a name that
promises it. It holds the EA channel's threads and every room's that is
not archived. A muted room's threads stay: a mute quiets a room's counts
and its notices, not the owner's own conversations. Scheduling's threads
join only while they wait on him (Needs you, or a card that waits for a
tap), since Home already lists each meeting as an item and the rest of
Scheduling's threads are the bot's own work. The DM's cards are Home's
items, and the digests are reading (To read on Home) the bot takes no
reply to, so neither is in the list; nor is the health room, in either
mode: it is the log of the system's own posts, reached from the status
sheet (Debug mode).
`GET /api/everything` pages it (`WebStore.everything`): the newest 50 by
first message, then 50 before the oldest one shown, read from the
messages newest first so a page costs the same however large the store
(about 8 ms on a made-up store of 50 rooms and 10,000 threads).

The list is in a channel's order: each thread once, by its first message,
the newest by the box, each row as a channel's (its first message, the
cards that wait on it, its reply line), and a project's row has the
project's colour and name as a small tag by the first message's time; the
EA channel's own rows have none. A reply in an old thread moves no row, so
nothing jumps under the owner's eyes. The conversations the owner worked in
are **Recent** (Recent), which Find lists first with nothing typed; no
strip of them stands above the box. The other way, Everything
in order of the latest reply (Slack's Threads view), was tried and left: a
row's time is its first message's, so the times on screen run out of
order, a reply moves a row while the owner reads, and Back could not find
the row he left.

A row opens its thread in place, with Everything still picked and Home
not narrowed; the header names the thread's project in its colour, and a
tap on it picks the project (the control, Home and its list), as its
row in the Projects menu would (in a narrow pane and on a phone the
project shows as its square alone, its name in the label). Back goes to Everything's
list, where the row he opened is where it was on screen. The thread's box
replies in it. Under Everything the box starts a thread in the EA channel
("Message <assistant>"); with a project picked the list is the project's
own and the box starts a thread there ("Message <project>").

**The picked colour is the page's own**, apart from the conversation on
show (`S.pick`). A place names its own (a room picks its project, the EA
channel Everything); a thread keeps the colour that holds it, since
Everything holds every thread, and moves it only from a project the
thread is not in (to the thread's project, or to Everything for the EA
channel's). So a link to a project's thread (a notification, a card's
pointer, Find) opens it under Everything from Everything and under the
project from the project; a fresh page opens it under Everything. Each
history entry keeps the colour it showed (`history.state`), so Back,
forward and a reload show it again.

**Back goes back.** An entry the app makes also keeps the address it left
(`from` in `history.state`, `goTo`). The row back of a conversation and
Back of an item (`goBack`) go back in history when that address is the
place they lead to. The phone's own Back after them then goes on to the
place before, never into what was just left, and a second tap before the
page moves takes no second step. With no such entry behind (a link on a
fresh page, a notification, a link from another conversation) they move on
to the place, as a link does. Either way the list is where it was left,
and the composer is the place's at once, before the page moves, so words
typed right after Back are its draft and Send posts them there
(`S.leaving`, `target`).

**Sessions follow threads, as before.** The bot's side is unchanged. In
the EA channel each thread is its own session (`chat_sessions`, default
`per-topic`): a new message in the channel starts a session of its own,
so unrelated asks keep separate contexts, and a reply continues its
thread's session. In a project's room every thread is bound to the room's
one specialist session (`_bind_room_session`: minted on the room's first
message and kept on the room's registry row, with the `room_specialist`
model and effort), so a new top-level message there continues the room's
long-lived session, and each turn loads the project's pack (the room
prefix names the project; `_project_pack_for`). The session starts over
when its transcript passes `rooms.rotate_bytes`
(`_maybe_rotate_room_session`; a follow-up in a thread it served waits
until twice that), and the new one starts from the pack and the journal.
A `#tmp-` room mirrors one session the same way.

**Done** is a thread's: on its row and in its header once open. A list
has no header; the top row's control names it. No number stands in an
open conversation's header: Back carries a
dot when the list it opens has something new in another conversation (One
number), and its label then ends ", new messages".

**A message for a project** is written with the project picked: the box
then says "Message <project>" and starts a thread in that project's
conversation, so its turn has the project's context as above. The box
has no project tag. Words typed under Everything stay in Everything's
draft when a project is picked (each place keeps its own draft), and are
back with Everything; a message already sent under Everything can move
(the offer below). New project is in the Projects menu (where the
install opens rooms; it asks the bot "open a room for <name>", as New
room always did).

**The offer to move a topic.** A new topic in the EA channel
gets the same pack match as before, and the turn is unchanged. When the
words name a project with an open room (the host's `project_hint`,
`web_rooms.hint`: `match_projects` at the pack's threshold, and the room
the owner's record names), the answer to the post carries `suggest`
(`{"channel", "project", "name"}`), and once the reply is in the app
shows one line under it: "This sounds like <project>." with Move this to
<project> and Not now. Move sends the thread's first words to the
project's conversation as a thread of its own and shows it; nothing
moves by itself. The offer lives in the thread, in the page that sent
it.

**Give a file.** A file dropped anywhere on Home is given to the
assistant, the way one forwards something with "FYI"; where there is no
drag (below 900px, or a touch screen with no pointer that hovers) a Give
a file button sits under the action list, so it never pushes the list
down. Under Everything the files go to
`POST /api/intake` (the upload's form: 1 to 10 `file` parts and a
`nonce`, never a `thread_key`), which starts a thread in the EA channel and
files each one with its project by what it holds (Filing a dropped
file); that thread opens beside
Home and its receipt comes there as a card (`file_filed` with Wrong
project, or `file_ask` with the close projects, No project and a menu),
whose buttons are ordinary card actions. With a project's colour picked
the owner has said which project: the files start a thread in that
project's conversation, as an ordinary upload, and it opens. A bot with
no intake route (it answers 404) takes them as an upload in a new thread
of the EA channel. The same limits as the box hold:
10 files, 50 MB, 10 MB away from home. A drop on the conversation still
puts the files in its box.

**Where the old places went.**

| Before | Now |
|---|---|
| Action requests | Each request that waits for a tap is an item on Home (as one list made it); a tap opens its card in the item's thread in chat, with the same buttons on the card's own route and the same rules (`reqBody` in the item, from `GET /api/requests`). A link to a card (the bot's pointer, a notification) opens its item; one Home does not list opens its thread beside Home. A topic of the DM shows no box, and a line says to ask in the conversation. Answered requests stay reachable through Find. |
| Scheduling | Home's meeting items (Reply with times, Send an invite); a link opens its thread beside Home, and the row back shows Everything's list, which holds Scheduling's threads while they wait on the owner. |
| Mail digests | To read, at the side of Home: the newest four, each opening beside Home with the line that says the bot reads no reply. The menu on its heading (⋯) mutes or unmutes the digests, the sheet a project's options use. |
| Recent | The conversation's rows, the newest by the box; the ones the owner worked in come first in Find with nothing typed. |
| Ask Tacitus | The conversation beside Home. |
| Needs you | Home's Answer needed items (one list); its Older shelf is Still open at Home's foot, where Done with the N conversations (two or more) marks each one done after one question, as the shelf's Done for all did. |
| Rooms, Archived | The Projects menu, which the top row's control opens: every project, and the archived ones under Archived. |
| New message, New room | The conversation's box starts a thread; New project in the Projects menu. |
| Mark all as read | Gone: Home is the one list of what needs the owner, and a dot marks what is new. |
| The menu's width, the phone's tab bar | Gone. |
| The install line at the menu's foot | The top of Home; Settings has its row too. |
| Powered by | The foot of the Settings menu. |

The DM, the scheduling channel and the digests stay as storage and
routing targets where the bot needs them; nothing opens them by name.

**What the old layout's controls became.** The long press on a thread
card that marked it done: Done in the conversation's header, and Done on
a conversation's item on Home. The thread filters: each row's mark, and Find or ask.
Needs you's Older shelf and its Done for all: Still open, with Done with
the N conversations. The digests' Mute: the menu on To read's heading.

**Where you answer.** Settings, Home, offers In the conversation (a card
you ask for comes under the reply, and Home's item links to it) and On
Home (it waits in Home's item, with the bot's pointer in the
conversation). Every existing install keeps what it does today, and one
choice always shows picked: a value that gathers the cards in one place
is On Home, whether stored (`cards` `"dm"`), a store from before the
choice (its record `"dm"`), or the old In Action requests (`"one_list":
false`, read as one list on with its cards gathered); `cards` `"thread"`
is In the conversation, and so is a new install with nothing stored (its
store's record `"thread"`, as before). Nothing is written until the owner
picks; an older copy of the app that sends In Action requests saves On
Home. The bot's words say where a
card is in the same terms: its pointer ("The Send button for this draft
is in your list on Home: open it", `card_place`), its prompts and the
install overlay. The DM keeps its name in the app's header (a topic of
the DM, which only taps answer) and in the bot's conversation index, the
two held equal by `tests/test_bot_wiring.py`, and Find no longer lists it
as a place.

## Popovers, menus and dialogs

Every popover, menu and dialog lets go the same way (`popOpen`,
`popovers` and `dialogs` in app.js). One popover or menu is open at a
time: a message's options, a Home item's Later
days or line, a card's day control. A click or a tap outside it
closes it, Escape closes it, opening another (or a dialog) closes it, and
the focus goes back to the control that opened it, or to its copy when a
redraw replaced that control. No popover dims the page: only a dialog
has a dimmed backdrop.

A dialog (Projects, a project's options, To read's menu, Settings, Find or ask,
New project, Add a device, a card's form) closes with a press on its
dimmed backdrop that starts there, and with Escape (a Settings page goes
back to its menu first). One where words were typed (a rename, a card's
form) keeps them: only Escape or its own buttons close it. A sheet docked
at a phone's foot closes with a swipe down too, from its top or with its
list scrolled to the top (Today's tray follows the finger instead: Home
beside the conversation). Closing gives the focus back to the control
that opened the dialog.

The conversation's header is opaque: nothing that scrolls under it shows
through its words.

**The layout rules, as a class** (`tests/webui_layout.py`). The browser
tests check the screen by geometry at a grid of sizes (a computer's
windows 1187x857, 1440x900, 1024x700 and 1280x600; the phones 382x678,
594x820, 669x380, 867x587 and 951x585; and the keyboard-up sizes of the short
screen) in every state a person reaches, on data that reaches the edges
(thirty projects, one with a long name, a long topic title, a long reply
scrolled halfway): no two controls share pixels and none is partly under
another element, save one scrolling under an overlay above its scroller;
a control is cut only along an axis its container scrolls and has room to
show it whole (a linked picture taller than its list scrolls); whatever is drawn over a scroller is opaque and above it;
a popover lies inside the screen, has an edge a person can see, keeps its
parts apart and, covering most of a pane, dims the rest; the top row's
control is whole inside its row with room for a word of its name, a
picked project's colour shows under the row, and the open Projects menu
marks the row the control names; an open conversation's header is one row
with each part inside it and room for the title's words
(`tests/test_webui_no_overlap*.py`, one file per area of the grid).
Each popover and menu is opened and let go by Escape, by a press outside
and by opening another, and each docked sheet by a tap on the dim and a
swipe down (`tests/test_webui_popovers.py`). `WEBUI_FONT="DejaVu Sans"` runs the layout tests with another machine's font (the CI runners' is wider), the way a break that shows only there is found.

## Find or ask

One box finds what the owner names, whatever kind of thing it is: a
place, a to-do, a person, a conversation or a message. It takes the place
of the search pane and of the Jump to dialog.

**The rule** (`chat/find.py`). Each word typed must fit the row. A word
fits a word of the row's title when the title's word is the same, starts
with it, holds it (three letters or more), or is one typing error from
its start (four letters or more: one letter wrong, missing, added, or two
swapped). A fit in the row's detail counts half. Case and accents do not
matter. Rows are ordered by fit, then by `rank`, then the newest first.
A state word ("open", "waiting", "closed", "done", "archived") at the
start or the end of the words is a filter, not a word to find; when it
leaves no to-do, the bot reads it as a word.

**The rows** (`WebFrontend.find`, `GET /api/find`).

- To-dos and people come from the host (`Home.findables`,
  `home_screen.findables`), made in code from the ledger's rows with no
  model: each item Home lists or holds, under Home's own ref and words
  (`on_home`); each other open row, worded from the row alone
  (`_row_item`); each row closed in the last 60 days (300 at most, one
  per mail thread) with when and by whom; and each person who sent an
  open row, with the count. A kept row has keep_gate's fixed words and
  names no person. One reading of the rows serves 30 seconds of typing.
- Conversations are every thread by its name (`WebStore.thread_titles`:
  the name the owner gave it, else its first message's card title or
  first line), the digest channel's left out. The list is kept until a
  new event comes, 30 seconds at most.
- Messages are `WebStore.search`'s hits for the words; the index
  forgives no typing error.
- The health room gives no row, in any mode (Debug mode).

The app ranks the places itself (it names them: `fits` in app.js, the
same rule without the typing error) and shows them at once; "archived"
lists the archived rooms.

**What a row opens.** A place or a conversation opens in its pane. A
message opens its conversation with that message ringed and its words
marked. A to-do that Home lists opens in its thread in chat. A to-do Home
does not list (a row that waits on someone, an older closed row) opens a
new conversation in the EA channel with `About "<title>" (<state>): ` in
the composer. A person puts the name in the field and shows that
person's to-dos. The last row, "Ask Tacitus", opens a new conversation
with the words in the composer; nothing is sent before the owner's Send.

## Filing a dropped file

The owner hands over a file the way he would forward it with "FYI": he
drops it with no conversation chosen, and the bot works out what it is,
files it with its project and keeps it as background. A meeting
transcript also gives its decisions to the project's journal and its
to-dos to the ledger.

**The route.** `POST /api/intake` takes the upload's multipart form (1 to
10 `file` parts, an optional `text` and `nonce`) and no `thread_key`. The
files start a new conversation in the EA channel, exactly as an upload
there would, and the message the core gets carries `raw["intake"]`
(`WebFrontend.web_intake`). The answer is the first file's stored row:
its `channel` and `thread_key` name the conversation the receipts come
to. In shadow mode the mark does not cross to the primary, so the files
arrive there as an ordinary upload.

**Why the EA channel.** The receipt is something done in the owner's
name, and the EA channel is where he reads what was done; a conversation
of its own per drop keeps one topic per session, and "did you see that?"
has a place to point to. The project's room gets only a transcript's
turn, where the room's session holds the project's context.

**The filing** (`preprocessor/chatbot/file_drop.py`, in code, no model).
Each file is saved to `~/.ea/uploads/` and read as the resident
(`file_intake.inspect_file`: `sudo -u ea-bot python3 -I file_intake.py
inspect`), so the zip, XML and PDF readers never run in the owner's
process; its answer is checked as data. The reading says the file's kind
(a .vtt or .srt, or text where two speakers each speak twice with three
timestamps, is a transcript; .xlsx .xlsm .csv .tsv a spreadsheet; an
image; else a document, or unknown when nothing reads it) and gives a
one-line gist. A transcript's cues are joined per speaker with the times
dropped, into `<file>.turns.txt` beside it. The project match is
`project_store.match_projects` over the file's salient part: its name,
the words typed with it, the speakers, the title and the first 1,500
characters, with the owner's own name taken out (he speaks in every
meeting).

| Best score | Lead over the next | What happens |
|---|---|---|
| 3 or more | 2 or more | filed under that project; the receipt names it, with Wrong project |
| 3 or more | 0 or 1 | asked: the close projects as buttons |
| 1 or 2 | any | asked: each project at 1 or more as a button, three at most |
| none | | asked: the menu alone |

A score of 3 is a deliberate signal (the project's id, a name-like alias,
its full name) or three weaker ones (three of its people speaking). Every
file is one row of `project_files` at once, under its project or under
none while the owner chooses, so it is findable by date the moment it
lands; nothing is placed in a project on a guess.

**The receipts**, one per file in the drop's conversation:

- `file_filed` (an `undo` card, no push): "Filed <name> under
  <project>.", the gist, why it matched, where a transcript is being
  read, and Wrong project, which asks again without that project.
- `file_ask`: "Which project is this file for?" (no file name in the
  title, which is the push), the name and gist, the closest projects as
  buttons, No project, and every other active project in a menu. The
  answer turns it into a status line.
- A plain line for a file nothing can read, or one that did not save:
  what went wrong, and that nothing was filed.

A move (the owner's pick or a correction) takes with the file its journal
entries (`journal --file-id`) and its ledger rows (`--set
source_file=<id>`); to no project, the journal entries come off.

**A transcript's turn.** Once a transcript has its project (a clear match,
or the owner's pick), one model turn reads it with a fixed instruction
(`filedrop_transcript_prompt`): in the project's room, a new thread
opened by one line, when rooms are on and the project has one; else in
the drop's conversation. It journals each decision under the project,
adds a ledger row for each thing the owner agreed to do (a deadline when
the meeting set one, else `--closes-on manual`) and a `waiting` row for
each thing he asked of someone, ties the matching calendar event to the
file (`link-file`, after a read of the calendars), and replies in five
lines or fewer. It drafts no mail and stages no event. It runs on the tier
any message in that conversation runs on (model_tiers.resolve for the
room or main lane); the stakes rule reads the dispatch's text, which is
the fixed instruction, not the transcript, and no keep level applies to
an upload.

**Did you see that?** A filed file is findable three ways: Find reaches
its receipt (the card's text holds the name, the project and the gist;
a file row's own text is only the words typed with it), the project's
pack lists its recent files with each path and gist, and
`project_store.py files --since <day>` or `--query "<words>"` lists them
for any turn.

**The app's part.** A drop anywhere on Home, or Give a file where there
is no drag, posts the files to `/api/intake` (Home beside the
conversation, Give a file) with the same `file` and `nonce` fields and the
same checks as the composer's upload (10 files, 50 MB, 10 MB away from
home). The conversation it starts opens beside Home, and the receipts come
there as the stream brings them: a card of kind `file_filed` or
`file_ask`, whose buttons and menu are ordinary card actions, or a plain
message. With a project picked the files go to that project's
conversation as an upload instead. The stub server answers the route the
same way (`intake`; a name with `ask` in it gets the question, a `.bin`
file the plain line).

## One number

A number in a badge means one thing: how many things wait on the owner,
the items Today lists. The badge is orange, the colour that means one
thing too (One orange, below).

- **Today.** The line above the composer on a phone shows the
  whole count (`S.home.left`), and the page's title starts with the same
  number, "(6)" (`waitingAll`). A `home` event reads Home again behind
  other windows too, so the title keeps up there, and the page reads it
  again when it comes back into view.
- **A project.** Its row in the Projects menu shows what waits there
  (`waitingIn`), and the menu's Everything row shows all that waits.
  With a project picked, its Home says in words how many things wait
  outside it (`waitingOut`). The top row's control carries no number.
- **A new message is a small quiet dot, never a number**, and a screen
  reader reads it as "new messages": on the top row's control (something
  new elsewhere), a row of the Projects menu, a digest under To read, and on the way back from an open
  conversation when another one in that list has something new (`newIn`). A
  muted place shows none.
- **What is new below the rows read** puts the dot on Show earlier, which
  leads to it, and on the top row's control (`earlierNew`). A Scheduling
  thread that does not wait on the owner is not in Everything's list, so it
  puts no dot there.
- **A thread's own line says it in words**, "3 new", with no badge.
- **With Home off there is no Today.** The title counts the requests that
  wait for a tap (the DM's `waiting`), and the menu's rows carry dots only.

## One orange

The app has one ground in each theme (near black in the dark one, paper
in the light one), one wash a step from it (the owner's own bubble, a
quoted body, a pressed row, a picked choice), one ink, one grey, a
hairline and a stronger line for an edge that must be seen. Nothing is
raised: no box casts a shadow, and a dialog, a sheet or a popover is the
ground with the stronger line round it, over the dim. The stylesheet
keeps its older names (`--panel`, `--own`, `--accent` and the rest) and
gives them these few values; `tests/test_webui.py` holds the names to
them and holds each pair to its contrast.

**Orange means one thing: this waits on the owner.** Its own name is
`--wait`, and only these read it:

- the number in a badge (One number);
- the Needs you sticker on a conversation's line;
- the left edge of a Today row that is due soon or overdue, and the word
  Soon or Overdue in an open item's header; a calm row's edge is grey;
- the left edge of a card that has a button or an answer to give; a note
  whose one button undoes what is done (the bot's `undo` mark) does not
  wait, and its edge is grey;
- the one button that sends or creates on a card with the lock (Action
  requests): Send, Create, Publish. The welcome's sample card shows both.

Everything else that was the accent is the ink: a link (underlined),
Back, the focus ring, what is picked, a switch, a mention, a reply
count, a new message's dot, the composer's Send, and every other main
button (Save, Install, Update, Draft, Next), which is filled with the ink.
A warning that does not wait on the owner is the ink with its word or its
shape. Red is for a step that deletes (Archive, Delete, Remove) and for
what failed (an error line, the light's red disc). A project's colour is
data and stays: its square, the tint of its picked row in the Projects
menu, the line under the top row. No rule blends two of these into another colour, and
a field's hint is the grey, never the browser's own. Under a mouse or a
finger a filled button lets a tenth of the ground through, so the near
black of the light theme answers as the cream of the dark one does.

## Unread

The bot keeps the read state, per thread, and every device shows the
bot's counts (`WebStore.mark_thread_read`, `_counts`).

- An unread message is the bot's, live (never a history row), and after
  the latest of three marks: the channel's floor (`reads`), the thread's
  read mark (`thread_reads`) and the owner's last live message in the
  thread.
- A thread's count is its unread messages; a channel's `unread` is the
  sum over its threads.
- The owner's message reads its own thread, never the rest of the channel.
- No GET moves a mark: a list, a thread or a search the app reads is not
  the owner reading.
- The app marks a thread read with `POST
  /api/channels/{ch}/threads/{thread_key}/read` when the owner looks at
  it: on opening it with the page in view, on a message landing in it on
  screen, and on the page coming back into view with it open.
- The post carries `upto`, the newest message the app shows; the mark
  moves to it (or to the thread's newest message without one) and never
  back, so a message that lands in between stays unread.
- A move that changes the counts appends a `read` event with the
  channel's new counts; every open app takes them.
- The channel's floor then rises to just under its oldest unread message
  (to its newest message with none), and the thread marks under it go:
  the counts read only the rows above it, and nothing read turns unread.
- A store from before keeps its channel read mark as the floor.
- Each count the bot sends (a channel row, a `channel` or `read` event, a
  read's answer) carries `as_of`, the last event it takes in; the bot
  reads the counts in one transaction, so they take in every event up to
  it and none after.
- The app takes a channel's counts only from an answer whose `as_of` is
  no older than the last event of that channel it took in, so a late
  answer never undoes a newer read; it counts each message event after
  them itself, once: one for a bot message, the thread cleared for the
  owner's own.
- The screen shows these counts as a dot, or as words on a thread's line
  (One number). The thread on screen shows none while the page is in view.
- `POST /api/channels/{ch}/read` reads a whole place up to its newest
  message; the app has no control for it (Mark all as read left with the
  menu, Home beside the conversation).
- The app takes every count from `/api/channels` again when its stream
  opens again and when the page comes back into view: an iPhone's
  home-screen app loses its stream while it is away.
- A thread read on any device drops the push queued for a message it
  shows (Notifications, Quiet hours). A read sends no clear: that stays
  with the page that shows the thread (`/api/push/seen`).
- A notice the system posted for itself moves its own thread's mark once
  nothing is left to do about it (System notices).

## System notices

The owner's unread count in Ask Tacitus means that someone or something
wants him. A notice the system posts for itself stops counting once
nothing is left to do about it: the bot moves its thread's read mark up
to the notice (`WebStore.mark_thread_read` with `upto`), so a later
message in that thread stays unread. Nothing is deleted or hidden, and
the move sends the `read` event every open app takes.

A poster names its notice (`notice=` on `chat_notify.post` and
`chat_alerts.post_to_chat`); on the web chat the thread it lands in is
kept in the owner-private `system-notices.json`
(`preprocessor/system_notices.py`), two weeks at most. The status light's
tick settles them, at most once in five minutes:

| Notice | Poster | Now |
|---|---|---|
| A priority alert | the priority check (`chat_alerts.notify_priority_emails`) | stays in Ask Tacitus, saying why it fired; stops counting once its mail is answered (the next check sees the reply in its conversation) or no ledger row on its message is open (archived, closed), or after three days |
| A run that could not do its work (Claude unavailable, a remote briefing that failed, a digest left in the inbox, a plugin that could not collect) | `run-agent.sh`, `run-plugin.sh` | on the web chat an entry in the status light's history, no post (Status light, History); only while the light is not running does it post, and then stops counting once a later run of the same job ends cleanly, or after three days; Home carries a briefing's; the run is recorded as failed (`scheduled_runs.py`), so three in a row show on the light as before |
| An alert for the status light that posted because the light was not running: the sentinel, the boundary audit, a plugin's integrity, a report | `chat_notify.post(..., light=)` | stops counting once the light runs again, since it shows the same state |
| The same for a check the owner must read: the sealed-mail tripwire, the persistence watch, an outbound review, a rule that changed | `chat_notify.post(..., light=)` | counts until he reads it |
| The posts quiet hours held, delivered as one | `quiet_hours.py flush` | stops counting after three days |
| "Nothing new since last run" | `run-agent.sh` | a diagnostic: posted only in debug mode |

A weekly tip and the replies to the owner's own messages are not
system notices: they keep the unread rules above. A standing rule added
or retired is a notice on the status light (Your rules changed). On Slack
nothing changes.

**From before the record.** Notices posted before it have no entry. The
owner marks the old ones read once, by hand:

    python3 preprocessor/system_notices.py cleanup            # a dry run: what it would mark
    python3 preprocessor/system_notices.py cleanup --apply    # mark them read

It takes the unread threads of Ask Tacitus that the bot opened with a
notice's words (a priority alert, a run that could not run, the
sentinel), that the owner never wrote in, and whose newest message is at
least three days old (`--days`).

## Recent

The conversations the owner worked in, his newest own act first
(`WebStore.recent`, `GET /api/recent`). The app reads the list once at
its start (`recentSoon`, and again when Find opens if that read failed)
and shows it in Find: with nothing typed, its conversations come first,
in this order. There is no strip of them above the box, and no button
that narrows the list to them.

- **What counts.** The owner sent a message there (imported history counts
  by its own time), pressed a button on a card there, or set its answer
  (Done, Not done). Done with the N conversations, at Home's foot, is one
  tap for many and counts for none (`bulk`). A press on a card also counts for the conversation
  that asked for the card. Presses and answers are kept in `owner_acts` as
  the owner's own requests arrive (`note_act`); a state the rules or the
  assistant set is not one.
- **What never counts.** What Tacitus does: its message never adds a
  conversation and never moves one. The owner's own last word, or his
  Done, never takes one out.
- **Where.** Ask Tacitus, every project, muted ones too, and Scheduling;
  the DM only where the owner wrote, since it takes presses for the whole
  app. An archived place, the digests and the health room (Debug mode) are
  left out.
- **The bot orders the list**, from the whole store and not from the page
  of threads the app holds, so every device shows the same one. Both walks
  (his messages, his presses) go from the newest back and stop at 20
  conversations. The answer is one read transaction with `as_of`.
- **It is read again** after the owner's message, an `acted` event or a
  channel change on the stream, when the stream opens and when the page
  comes back into view.
- A row's title is the name the owner gave the conversation (`name this
  conversation`, kept as `name` in the session registry beside the
  default title, which a new session's first words replace; a name lasts
  while the registry keeps the thread, two weeks idle), else the first
  message's card title or first line. A briefing's slice in a project
  room (posted only when the switch turns the slices on) opens with what
  it is about (the first item's title, "and N more" for the rest;
  `briefing_rooms.conversation_name`), so that line titles it once the
  owner answers it. The bot hands the names to the web
  front end (`conversation_names`, read at most once in 30 seconds and
  at once after a rename), and the threads, Needs you and search rows
  carry them too (`title`, a search hit's `thread_title`): the cards and
  the header use the same name.

## A passkey for Send

Where the Graph gate holds the mail sign-in (docs/security-model.md, The Graph
gate), Settings shows "Passkey for Send". A tap makes a passkey on this
device and posts its public half to `/api/settings/passkey`; the row then
shows a code and the one command that installs it
(`sudo bash deploy/enable-graph-gate.sh --passkey`). Nothing is on until
that command ran.

With a passkey installed, a tap on Send, Schedule or Send all is answered
`428` with `proof`: `{"challenge", "timeout_s", "keys": [{"id", "rp_id",
"origin"}]}`. The app asks the device to sign (`navigator.credentials.get`,
user verification required) and posts the same action again with `proof`:
`{"challenge", "assertion": {"id", "authenticator_data",
"client_data_json", "signature"}}`, each part base64url. A refused
signature is `403` with the gate's words. A device that wants a fresh tap
for its prompt keeps the request, says "Tap again to confirm on this
device", and signs on that tap.

The day pass: the `200` answer to a signed Send carries `pass` (and
`pass_until`). The app keeps it on the device, in IndexedDB, sealed with a
key WebCrypto made non-extractable; Web Storage holds none of it. When a later `428` says `"pass_ok": true`, the app
posts the action again with `proof`: `{"challenge", "pass"}` and no
signature. A pass that is wrong or over is answered `428` with
`"pass_ended": true`; the app drops it and asks the device to sign the
request it already has. A scheduled send says `"pass_ok": false`.

A passkey belongs to the address it was made on (a passkey a password
manager syncs to another device still answers only there). Only the gate
knows where its passkeys work now, and it says so in its request to sign
(`keys[].origin`), the answer to a tap. So Send stays on every Send,
Schedule and Send all card and can be tapped on every address of the app.

When the request names no passkey of this address, nothing is signed or
sent. That card says "Your passkey works at <host>. This window is at
<host>. Your draft is safe; nothing was sent." with Open this there, which
opens the same card at that address (`#/<place>/<thread>/<card>` there,
under the app's own path: `/api/me`'s `apps` has the app's address at each
origin it runs at, from public_url, the relay's copy and the hosted copy),
and, smaller, Use a passkey on this address too (Settings at its passkey
row: a tap there, then the one command on the computer). Send stays there
too: a second tap asks the gate again. A day pass is its address's own.

Before a tap the app has only what the bot remembers: the addresses of the
gate's last request to sign (origins only: the owner-private
`gate-passkey-origins.json`, `gate_passkey_page.origins`), which `/api/me`
carries as `passkeys`: `[{"origin"}]` (an address where this app is not
known to run is left out). The record can be old: a passkey installed or
removed since the last request, or an address that changed. A damaged file
reads as empty. So it only adds a hint beside Send on another address,
with no link: "Your passkey was made at <host>. Send may ask you to go
there." When a request to sign names this address, the hint leaves every
card at once. Settings' passkey row names the remembered addresses.
When the gate cannot use its passkey file, the row says so with the
command that tells what to do, and a tap makes no new passkey.

**One address per install.** A passkey, a day pass, the service worker and
the installed app are each their origin's, so the bot answers a browser's
load of the app's page (`Sec-Fetch-Mode: navigate` on `/` or
`/index.html`) by another of its own names with a redirect to public_url
(`canonical_page`), where public_url is https: a loopback name on the
bot's port (the computer itself: `localhost`, `127.0.0.1`, `[::1]`), the
public name with a trailing dot, and the public name's short first label
on the public port. tailscale serve answers on the public name and port
alone, so a second https name, an http name or the tailnet IP never
reaches the bot (the browser stops at the certificate first). The relay's
copy and the hosted copy are other servers and other origins by design:
they get the notice above, never a redirect. A script's fetch, a file and
every `/api/` route are untouched.

## Action requests

The DM (kind `dm`, id `dm`) holds what waits for a tap (Send, Create,
Reschedule, Delete, Schedule, Publish, a close proposal, the Replies
card, a plugin's button). This contract calls its requests Action
requests (`GET /api/requests`); the app has no list of them now: each
request that waits is an item on Home, its card opened in place there
(Home beside the conversation, Where the old places went), and the bot's
words say the card is on Home. The id, the kind and the store are as
they were. One list is always on (Home, "One list"): the replies, the
close proposals and notes and the case cards are Home items, and a
bullet below about one list off holds only in shadow mode.

- **Button presses only.** Its conversations show no composer and the
  place no New conversation; a line in the composer's place says to ask
  in Ask Tacitus, with a link. A message or an upload posted to it (an
  app from before, a script) starts a new conversation in the EA channel
  (`WebFrontend._reroute`): standalone, the bot's line opens it and names
  the request it was written on (its title, its first three fields and a
  link), then the owner's words follow and the bot reads them there; in
  shadow mode the words go to the primary's EA channel as a new
  conversation. The route answers the stored message in its new place, so
  nothing typed is lost. A card's own words go with its press, as before
  (CardAction.ask: the field above its buttons).
- **Words the bot asks for go to Ask Tacitus.** Edit on a Send card asks
  for the change in the draft's conversation; when that conversation is in
  Action requests, or there is none (a draft from a scheduled run), the
  question opens a new conversation in Ask Tacitus and the card points
  to it (`ChatFrontend.dm_takes_text` is false on the web chat). With one
  list, it asks in the item's own conversation and the revised draft
  draws the same card again (Home, "One list").
- **The list: one block per request** (`GET /api/requests`,
  `WebFrontend.requests`, `action_requests.py`). A request is a card or
  its status line in the DM, at the top or in a thread (a reply's next
  card, or a Replies card's rows from before), or a thread there that opens with a plain message (a
  notice, a device to approve, words the owner typed before). A gated
  card that lives in a conversation (Where you answer: in the
  conversation), and its status line, posted within the card's seven days
  in a place not archived, is a request too (`WebStore._elsewhere`:
  `elsewhere`, `place`): it counts in the DM's `waiting` while it waits,
  and Home lists it as a request whose Open goes to the card in its thread
  (`#/<channel>/<thread>/<message>`, which opens the conversation on that
  card), never a copy with buttons. The app shows no list of requests
  (Home beside the conversation): each that waits is an item on Home, and
  the app reads the list (for the cards it opens in place) at start and
  300 ms after a card, a status line or an update in the DM.
- **Folded**, an item says what to decide at a glance: the action in plain
  words (Send email, Create meeting, Move meeting, Looks done, Reply
  owed...), who it concerns (To, Attendees, Organizer: two names, then
  how many more), what (the subject or the event), an event's time, why it
  is urgent or how long it has waited, and the project as a small named
  tag. The bot sends every word, from the card's kind and labelled fields,
  never its body or its text; a card with none (an old card, a plugin's)
  shows its title. A folded item has no button of the card's: Send lives
  inside the opened item, beside the recipients and the body.
- **Opened**, with a tap, Enter or Space on its Home item (a button with
  `aria-expanded`), the item shows the card as the thread view draws it
  (`renderCard`: the fields, the body in full, the quoted thread, a
  link's target, the field for an action that takes a line) with the same
  buttons, which post to the card's own route (`/api/cards/...`) with its
  own value: a new way to see the card, never a new way to confirm. A
  device the bot does not let press cards sees them greyed out, as
  anywhere. Under the card come the bot's lines in its thread (an Edit
  question's pointer, Draft's progress) and a link to the conversation
  it came from. A case's card has its briefing above it (Home, "The
  briefing on a case"). The body scrolls with the page. An answered
  request opens to its status line, with no button. The bot's pointer
  (`#/<dm>/<thread>/<message>`) opens its Home item; one Home does not list
  opens its thread beside Home.
- **A question answered in place.** A card that carries `question`
  (`ConfirmationCard.question`: a Replies row that waits on the owner's
  decision, or Tacitus's one more question about it) folds to "Answer
  needed", its question and who wrote. Opened, the question is the
  headline, with who wrote and how long it has waited, then one "Your
  answer" control: the card's quick answers (its `reply_choice_*`
  actions), each one tap that answers, and a line (the action that
  `ask`s) with one primary button, Draft. With quick answers
  the button shows only once the line has words; with none it is there,
  pressable once a line is typed. Enter in the line presses it; the line
  scrolls above a phone's keyboard. Each press is one
  of the card's own actions on its own route with its own value; Later
  and No reply needed stay below as quiet buttons. Slack keeps its path
  and words: the thread takes typed answers there.
- **Each reply that waits is its own request.** The day's tick
  (`_post_reply_queue`, from 08:00 local and outside quiet hours) posts
  each thread that waits for the owner's reply as its own card at the top
  of Action requests (`_reply_blocks_up`), tagged with its row, oldest
  first: no card to press first. A row whose card is still live (its
  block, or the question or could-not card a turn left) never gets a
  second one: that card is drawn again in place, with no push, when what
  it shows changed (`_reply_sig`: where the reply stands, the question and
  its answers, the owner's earlier word) or its age did, and a could-not
  card keeps its reason until its row changes. At most ten wait at once
  (`REPLY_CARD_MAX`); the rest come on a later day. A row whose reply is
  being written gets none. The day's new blocks notify once
  (`one_push`): "N replies wait for you.", never a push per block. A
  block whose row the owner moved to later elsewhere (Later on Home) says
  "Later. It comes back on Friday." when it gives way, never that the
  thread no longer waits (`_reply_gone_line`). A Replies card from before
  ("4 replies wait for you", One by one) gives way at the next tick, and a
  press on one posts its rows' cards the same way. Slack keeps its daily
  Replies card and One by one.
- **The place pressed shows the result.** A Send, Schedule or Create card
  turns into its status line ("Sent.", with the rows it closed). The
  conversation that asked for the card gets that line once more, with no
  push (`_post_result`); a conversation in Action requests (a reply turn's
  thread) and a draft from no conversation get none: the card says it. A
  revised draft's new Send card goes up first, and the old card's line
  links to it ("Revised. Its new Send card: open it."), never "below":
  the list shows the newest first. Slack keeps "below", where it is true.
  A card that lives in its conversation (Home, One list, "Where you
  answer: in the conversation") shows the result on itself there, and the
  conversation gets no second line.
- **A sent reply that agrees a time offers the invite.** When the reply on
  a Send card takes one of their times, confirms the time they took from
  the owner's offer, or sets one time itself, and no invite for it is on
  the calendar or waits, the same card is drawn again once it went
  (`invite_offer.py`, kind `invite_offer`, "Send an invite" folded): the
  send's status line, "Next step: the calendar invite for Tue Dec 8,
  2:00-2:30 PM MT. Nothing goes out until you tap Create." and one button,
  Send an invite. It waits in the list again and stays open where Send was
  pressed. A tap stages the Create card for that time with the reply's To
  line as attendees, and the card's line links to it ("The invite for ...
  is ready. Tap Create on its card to send it."); Create is still the
  gate. The button goes by itself when the time passes, after 48 hours, or
  once the meeting shows up on the calendar. The same holds after a send
  from Outlook that settles the card; Slack draws the card plain.
- **One pointer, from the bot.** The bot posts one line in the asking
  conversation that points to the card (":lock: The Send button for this
  draft is in your list on Home: open it"); none where the card itself is
  in that conversation. The model's prompts tell it
  never to say where the card is, and the bot takes such a clause out of
  its reply before posting (`style_guard.strip_card_pointers`: "The Send
  button is on its card on Home.", and the old "... in Action
  requests."). A reply turn's own lines in
  Action requests name no script or mail verb and no full draft id
  (`style_guard.plain_turn_text`): "`create-reply` created the draft.
  Draft ID: ..." reads "Created the draft."
- **Off the reply lists while it is held.** A thread is on no reply list
  (the cards, Home, the briefing's queue line) while a briefing run's
  record says its message needs no reply now (`left`: the work is done
  elsewhere, such as a document in review) or while the Scheduling
  channel holds it: the bot marks the open scheduling row of each mail
  conversation it has a Scheduling thread for (`_sched_mark_held`,
  `ledger.sched_held`), and when that row closes or that thread is done,
  a reply still owed comes back.
- **The same two quiet choices on every reply.** Each reply card ends
  with Later and No reply needed, the words and the order of a reply on
  Home. Later takes a day (`CardAction.date`, tomorrow to a year on, as
  Home's Later): the day control starts three days on, and its button
  says the day; Slack shows a date picker named Later; a thumbs down with
  no day is three days on. No reply needed deletes the row's draft and
  closes the row and the thread's other reply rows (`user_handled`). The
  draft is deleted in the mail program it is in, Outlook or its Gmail
  account; when that program does not say that it deleted it, nothing
  closes, and the card keeps its buttons and says why (`fail_card` for a
  Send card). While the delete runs, no press sends the draft (the row of
  its Send card is `deleting`). A
  line typed on the card that says only that no reply is needed ("No
  email necessary", "no reply needed", "don't reply": `ledger.no_reply_line`,
  the whole line in a fixed form, never part of a longer line or a
  question) is No reply needed, never a draft turn. On Home the same line
  in Draft with my words or an answer is Home's No reply needed, with
  its Undo.
- **A letter case.** A new letter request is one card, kind `letter_ask`
  ("Letter request" folded): Will you write it? Yes, Yes and ask for
  materials, No; with the destinations, their dates and what the request
  already included (what the person sent; a count for kept mail). No
  reaction answers it. A new mail whose person may be an open case's
  person asks that first, on its own card ("Is this the same person?":
  Same person, Someone else; the store remembers the answer), and the
  decision follows the answer. Its yes carries the case's one date in the
  same tap ("Yes, by Tue Dec 1", the earliest date a place states; "Yes, by
  another date", a date picker; with no date stated the yes itself asks for
  one), so a date is never asked again. A yes with no date takes the
  earliest date a place states, and one line in Action requests names
  every case dated that way, with nothing to answer. Only a case with
  places and no date anywhere gets one date card ("When will you write the
  letter for ...?": Pick the date), once; a case with no place waits. A dated case is quiet until its lead time (7 days
  for a letter): no card, not on Home, on no daily list. Then it has one
  live card, kind `letter` ("Letter"): "Time to write the letter
  for <person>: due Tue Dec 1, 4 places.", each open destination with its
  state and how it is submitted (its own date only when earlier than the
  case's), what is missing, a link line per portal, and Draft the letter
  (Edit the letter once drafted, the card's only field of words), Change
  the date (a date picker), Decline and a menu for a place already
  submitted. Once the letter is ready the card is the delivery list:
  Submitted per destination (a menu for more than three), Submitted: all,
  Edit the letter; a place that asks after that is one line with its
  link. The card is posted again only when what it shows changed, or on a
  loud rung of the date (the day before, the day itself, the day after),
  the old one retired, so it tops the list and pushes. A press that did
  nothing (a date answer with no day, a refusal) redraws its own card with
  the bot's words (`failed`), open; it never brings a second card. Each value names the case and its open rows as `rows`, never
  `ledger_id`: the block's project and urgency edge come from them (and
  the case's own nearest date, `web_requests`), and Done never
  closes a destination. A press runs `letter_surface.answer`
  (`letters_work.answer` decides what each answer does); a turn it asks
  for runs in the card's thread (`_post_letter_cards`, `handle_letter`).
  Every other kind of work case (a review, a form, a report:
  `case_surface.py`) gets the same two cards with its own words, kinds
  `case_ask` ("Work request") and `case` ("Work"), actions
  `case_*` (`handle_case`, `case_surface.answer`; a part is `part` in a
  value). A case block is posted again when a message from the other side
  comes after it, with that message on its first line. A delivery notice
  that matches no part for sure is a `case_ask` card "Which one was it?"
  (`case_which`, one button per part and None of these).
  The web app draws both with `renderCard`: their answers are buttons,
  not the question control, which gathers `reply_choice_*` answers only.
- **A reply's turn shows its real outcome, never a guess.** On the web
  chat (`ChatFrontend.dm_takes_text` false) a press records the row's turn
  in the owner-private `reply-turns.json` (`_reply_begin`: the row, its
  card, the progress line's id) and turns the card into "Writing the
  reply" before the turn starts; the list keeps it on top (`working`).
  The card changes again only on an outcome of that turn, read when the
  turn itself ends (`handle_message_async` calls `_reply_turn_ended` on
  done, stopped, cut at its limit or failed; a turn that stopped before its
  run, with the EA paused or its session busy past the wait, ends when the
  dispatch returns):
  - the Send card of a draft the turn made (the run's own journal records,
    `_surface_run_drafts`), or any Send card whose draft names the row
    (`--ledger-id`, `_reply_draft_carded` from the registry write): the
    card links to it, and the app opens it in the block's place (`next`).
    A Send card that posts late takes over the turn's card and any card of
    the row still live (a question, could not, Try again), so nothing
    wrong is left behind;
  - the turn's own record on the row, written after it began (`ledger.py
    note-reply`): `decision` is a new row card in the same thread with the
    answer control (its answer runs in the row's side session, so the
    turn that asked reads it); `blocked` is the "could not" card: why, in
    plain words, with Try again (the same answer again) and
    Ask (`reply_discuss`: a new conversation in the EA channel opened
    by the bot's line that names the row), and no answer control; `left`
    (or `escalated`) closes the card with what happened;
  - neither: the "could not" card, with the turn's own last words as the
    reason (its lines that carry the row's tag), or plain words for a turn
    stopped, cut at its limit, failed or lost. Words with no record are
    never taken for a question.
  The card says "Still writing the reply" after 90 seconds and writes it
  again every 10 minutes, so the list keeps it at work while the turn
  runs. A turn a restart parked or cut short ends in the next instance's
  run of it; one the old process left and no run took up within 3 minutes
  of the start, or one past its own limit, ends as lost. While a turn of a
  row runs, or another press holds the row, no second turn starts; a press
  on another card of the row says the reply is being written already, and
  a row whose draft exists offers its Send card. A card whose thread no
  longer waits says so within 10 minutes. A turn that did not start gives
  the same card back, in place, with Try again and the answer kept.
- **Each request's own lines.** The bot's posts for a Replies row carry
  the row's tag (`ChatFrontend.tagging`, the web store's `message_tags`):
  the progress line, the turn's own posts and the row's cards. A request
  takes the later lines with its own tag; one alone in its own thread takes
  its untagged lines; a line in a thread several requests share that
  carries no tag belongs to none and stays in the thread view
  (`action_requests.lines_of`, the requests route's `lines`).
- **The cue: urgency.** The block's left edge is its urgency, the one
  colour system; Soon and Overdue also carry the word, so colour is never
  the only sign, in light and dark. Overdue: its linked deadline passed,
  its event's start passed, or its buttons stop acting within a day (a
  card lives seven days). Soon: a deadline or a start by the end of the
  second working day after today (Monday to Friday, as the scheduler's
  earliest slot and the booking links count; the install keeps no list of
  working days outside its calendar's working-hours events): on a Friday a
  Monday or Tuesday deadline is soon, a Sunday start too, next Wednesday's
  is not. Or three calendar days of waiting, as the Replies card's rungs
  count (`action_requests.soon_until`; the edge is the one urgency horizon
  every surface shares, Home included, `botcore/botcore/chat/urgency.py`).
  Calm: anything else, no word. The waiting requests sort by it, then newest first. The
  deadline and the start come from the host (`request_context`,
  `preprocessor/web_requests.py`): the earliest deadline of the open
  ledger rows the card's buttons name or its mail conversation holds, and
  an event card's start from its staged payload, read without using it
  up. The project is a secondary tag: the project of those ledger rows or
  of the filed mail conversation, else the room the card's conversation
  is in.
- **The count.** The DM's count is the requests that wait for a tap
  (`waiting` on its row), not unread messages. With Home off, the page's
  title shows it (One number).
- **Needs you leaves out a tap.** Home's Answer needed items leave out
  what waits on a tap: a request, and a conversation whose only wait is
  its request (rule 2 or rule 2b of the states: the state row's `tap`,
  `thread_state.waits_on_tap`), so one request is never counted twice.
- **Names.** The front end's prompt strings name the place
  (`card_place`: "your list on Home" on the web chat, "your DM" on
  Slack), and every poster takes it from there (`chat_notify.card_place`):
  the bot's pointer (":lock: The Send button for this draft is in your
  list on Home: open it"), the scheduler's and the briefing's lines, the
  Replies card's own lines ("this DM" on Slack), the inbox scan's footer,
  and the install overlay, which tells the model to say that where its
  guides say the user's DM, and never to say itself where a card is (the
  pointer does). A case's line says "Answer on its card.", and its Home
  item shows that card in place (A card in its item). The pointer reading (`thread_state.POINTER_RE`,
  `closure_labels`) takes every name the store holds: "your list on
  Home", "Action requests" and "your DM"; a state stored with the old
  reason ("Its request in Action requests waits for you.") still reads as
  a tap.
- **Opening place.** The app opens on Home with the EA channel's newest
  topic beside it; a link or the address names any other conversation.
- **A day to pick.** Wherever Tacitus asks for a date, the app draws one
  control (`dayPick` in app.js), never a line to type a day in: a card's
  action with `date` (`{"proposed"?, "min", "max"}`, ISO days; its `ask`
  is the field's name), a Home choice or a next step with `input: "date"`
  (`min`, `max`, `proposed`), Later's Pick a date, and a window's
  `datepicker` (Windows). The action's button opens the control under the
  card's buttons and shuts it again: the browser's own date field within
  min and max, at the proposed day, and one button that says the day in
  words before it goes ("Use Tue Dec 1"), pressable only for a day in the
  range; Enter in the field presses it. A card posts the ISO day as the
  action's line (`text`), a Home choice as its `arg`. The proposed day is
  one tap only on the bot's own button for it ("Yes, by Tue Dec 1": a plain
  action, the day in its value); the app never makes up an action. The day
  picked and whether the control is open are kept by the card and action
  (`S.days`), so a redraw draws them as they were. A press the bot refuses
  (400) shows the bot's words in the card, which stays open with its day;
  a card the bot updates in place after a press that did not work carries
  its words in `failed`, shown as an alert line above the buttons, and
  keeps its place in the list.
- **No label without a name.** An action, a menu entry, a Home choice or a
  next step whose label has no name once its emoji is off (empty, or
  ending in a colon: "Submitted: " with the name missing) is not drawn:
  two such buttons could not be told apart.
- **The lock.** A lock before a card's title marks a press that passes the
  bot's confirmation gate: the kinds `send`, `bulk`, `schedule`, `event`,
  `event_update`, `event_delete`, `plugin`, `publish` and `browser` (the
  handlers behind `_reject_if_stale_confirmation` or a `request-confirm`
  token). Any other card (a letter's decision, the Replies card, a close
  proposal, a room picker) keeps its own leading emoji, and a lock in its
  title is dropped.

## The six verbs

Every button the owner presses, on a card, on Home or in a thread's
header, is one of six verbs, or Edit for a draft that exists, or Tell
Tacitus for the note on a Home item, or one of a meeting thread's two
fixed notes (Reply with times, Send an invite), or Not mine, For my
commute, Same matter, Not the same, Show this thread to Tacitus or Keep it
private again on an opened Home item, and the line after the press says
what happened in the same verb, then the one fact he needs ("Done. It is
off your list.", "Not done. Tacitus holds it until you want it.", "Later.
It comes back on Friday."). A line after a failure says what did not
happen and the one thing to do next ("Nothing was done. Try again in a
minute.").

| Verb | Its forms | Instead of |
|---|---|---|
| Send (behind the lock, with Cancel) | Send, Schedule, Create, Reschedule, Delete, Publish, Push, a plugin's own word | |
| Draft | Draft, Draft with my words, Draft: X, Draft the letter (the report, the answers), Draft a question: X | Draft it, Draft a reply, Draft the reply, Tell Tacitus what to say, Fill it in |
| Edit (an exception: change a draft that exists) | Edit, Edit the letter (the report, the answers, the draft) | Change the letter (the report, the answers, the draft) |
| Tell Tacitus (an exception: the one note on a Home item, a question, a direction or both) | Tell Tacitus | Ask, on the note box, which read wrong for a direction |
| Reply with times, Send an invite (an exception: a meeting thread's two fixed notes, the owner's own sentences, and Send an invite on a sent reply's card that agrees a time; the invite waits for Create, behind the lock) | Reply with times, Send an invite | Typing "get back to them with times" or "send an invite" |
| Not mine, For my commute (exceptions: the owner's own words on an opened item; Not mine closes it with no archive and the briefing learns from it, For my commute puts it on the next commute and Not for my commute takes it off) | Not mine, For my commute, Not for my commute | |
| Same matter, Not the same (an exception: the owner's answer on an opened item that may belong with another open item, same_matter.py; Same matter makes the two one item, Not the same keeps them apart for good) | Same matter, Not the same | Merge, Not a duplicate |
| Show this thread to Tacitus, Keep it private again (an exception: the owner's answer on an opened item whose mail is kept from hosted models, for that thread alone; "Kept mail" above) | Show this thread to Tacitus, Keep it private again | Allow, Unlock, Release |
| Done | Done, Done (N), Done: I sent it; a reply's No reply needed; a work part's Submitted (Returned, Delivered): X | Close, Close all, Mark done, Mark it done, Mark all done, Handled, Sent myself, Not needed, All submitted |
| Later | Later (Tomorrow, Monday, Pick a date), Later: waiting on them, Later: a day | Skip 3 days, Waiting on someone, Wait until a day |
| Not done | Not done | Still open, Reopen, Not done yet, Needs me |
| Ask | Ask, Ask: X | Open in Ask Tacitus, Ask about it, Answer it, Start it with Tacitus, Start: X, Continue in a conversation |

A question's own answers (Yes, No, the offered answers, a date, Open a
room and Not now under a new project's "Open a room for it?") are its
words, not verbs; so are a pick of a place (a room, a part), a link to a
place (Open it in Action requests, Open in Outlook), One by one on a batch
card, New Send card, Decline on a work case, Change the date and a
calendar Hold. Try again is only the retry of something that failed: a
draft that did not start (its line reads "The draft did not start. Tap
Try again.") or a briefing that could not be read. A word the owner
types before a card's code keeps working: each action keeps its `word`,
and the verbs reach it (`cards.WORD_ALIASES`). `tests/test_six_verbs.py`
reads every label the code can draw and fails on a word outside these.

## State

Each thread has one state, `needs_you`, `working`, `waiting`, `done` or
`none`, which the app shows as a sticker and gathers in the Needs you
view (with one list, Home lists the `needs_you` ones instead: Home, "One
list"). Rules set it at once on every change to a thread; the local model
(the routing table's `thread_state` task) judges what the rules leave
open, on a tick every 5 minutes; the owner overrides it from the app.
A conversation reads the cards it asked for in the DM (the `card_link`
table, from each card's own link and the bot's pointer, "is in Action
requests" or "is in your DM"),
a state past 7 days is marked stale, and a `needs_you` state a rule or
the model set, past a day, gets one "Still need this?" line from the bot
(the `nudges` table), which no rule and no model reads. It lives in this store alone (those tables,
`thread_state` and `thread_origin`, and `thread_state` events on the
stream): in shadow mode nothing reaches the primary, the nudge
included. The
rules, the model step, the tables and the routes are in
[webchat-state.md](webchat-state.md).

## The front end's verbs (A)

`WebFrontend` implements every abstract verb of `ChatFrontend`
(`botcore/botcore/chat/base.py`) over the store, the way
`MemoryFrontend` does (`memory_frontend.py` is the model for shape and
for the dispatch helpers `inject_message`, `click`). `post_card` renders
nothing itself: it stores the card JSON (kind `card`) and the UI renders
it; capabilities `{"buttons", "select", "files", "private_rooms", "reactions"}`;
`card_fits` always true (limits generous: `Limits(20000, 20000, 200, 0)`).
`prompt_strings()` returns web wording (platform "the Tacitus web chat",
format rule markdown, confirm location "the Send button is on its card
on Home", which the model never writes itself: the bot's pointer
says it). `llm_tool_grants()` returns "".

`post` drops a repeat: a text the bot already posted in the same thread
within `REPEAT_WINDOW_S` (15 minutes), with no message of the owner's
since, is not stored again. The caller gets the earlier message's ref,
and the log names that message (`a repeat of w123 ... was not posted`),
not its words. A post that opens a thread, a card and a file are never
held back.

Mirror entry points for shadow mode, all idempotent on `(channel, id)`:
`mirror_channel(id, name, kind, archived)`, `mirror_post(ref, text, author)`,
`mirror_update(ref, text)`, `mirror_card(ref, card)`, `mirror_card_status(ref, text)`,
`mirror_reaction(channel, msg_id, status, on: bool)`, `mirror_file(ref, file: FileRef, author)`.
Each writes the row and appends the event. One more serves the history
copy: `mirror_backfilled(channel)` appends one `channel` event.

Inbound dispatch from the HTTP layer goes through `self.registry`
(`dispatch_message`, `dispatch_action`) with `user_id = self.owner_id`.
In shadow mode `ShadowFrontend` sets `web.inbound = <callable>` so the
web front end hands the owner's web input to the composite instead of
dispatching it itself (see below).

## Rooms

On the web chat alone a project room (`#ea-<project>`) or a session room
(`#tmp-<id8>`) is a channel of kind `room` with the id `r<n>`. The bot
makes one through `create_private_room` when the owner says `open a
channel for <project>` (or `for session <uuid>`), when the picker's Open
button or a staged `pending-channel.json` names a project, when a
turn creates a project, and when the owner taps Open a room on Home's
offer for a project made outside a chat turn (A room for a new project,
above); the row's `channel` event puts the room in an open app at once.
The bot then names it in the owner room record
(`owner_rooms`), registers it under `r<n>` in
`~/.ea/config/ea-channels.json` (`ea_channels.CHANNEL_ID_RE` takes
Slack's `C…`/`G…` and the web chat's `r<n>`), and
posts the room's opening context as a thread of its own. A room the
bot made whose registration failed (the owner record names it, the
registry does not) is registered when the owner asks for it again. From then on
the owner's messages there reach the bot with the room's scope, the
room's specialist session starts on its first thread (the briefing posts
no slice there: Home lists the items; with `"briefing_rooms": true` in
remote-llm.json it does, `chat_notify` key `room:r<n>`), and the hygiene
pass archives the room of a dormant or closed project and reopens it
when the project is active again. An archived room takes no new
message from the app. In shadow mode a room is the
primary's (a Slack channel id) and the store keeps a copy under that
id.

The owner renames, archives and brings back a room from the app's room
menu (The web app). `PATCH /api/channels/{ch}` renames it and
`POST /api/channels/{ch}/archive` or `/unarchive` sets the store's
archived flag; each changes only a room (kind `room`), writes the row
with its `channel` event, and answers the row. Standalone, a rename then
reaches the core as a `channel_rename` message from the owner, as a Slack
rename does, so the registry's `name` and the owner room record's follow
(`ea-chat-bot.py`, `on_message`) and the bot keeps serving the room under
its id. For a project room the project's display name follows too
(`preprocessor/project_rename.py`, docs/ARCHITECTURE.md, A project and its
room rename together), and the bot renames a room itself, through
`rename`, when the EA renames its project. The hygiene pass reads the flag through `archived_map()`: a room
archived from the app is the owner's (`archived_by: user`) and stays
archived while its project is active; one brought back is noted as
reopened, and one brought back while its project is dormant or closed
stays open until the project's status changes (`kept_open` in the owner
room record).

In shadow mode the room lives on the primary, so the web front end hands
the change to the composite (`inbound("rename", channel=, name=)`,
`inbound("archive", channel=, archived=)`), which makes it on the primary
(`rename`, `archive`, `unarchive`), writes the row and, for a rename,
hands the core the `channel_rename` from the primary's owner.
`ChatFrontend.rename` raises `NotSupported`
by default, in words the app shows ("Tacitus cannot rename a room in
Slack. Rename it in Slack itself."), and the route answers 400 with them;
the web and Slack front ends implement it (Slack's `conversations.rename`,
where a name with capitals or spaces is a 400 in plain words). A name the primary holds is a 409, and any other refusal a
502 that leaves the room as it was. Archiving needs no new verb: every
frontend archives.

## Windows

A card button may open a window (a modal, Slack's view shape), as Edit on
a draft's Send card does. Each click on the web gets a trigger
(`WEB_TRIGGER`, `web:` and a random part) in its `ActionEvent` and in the
route's answer. The core calls `open_modal(trigger, view)` as on Slack; the
web front end takes a view only for a trigger it minted, one per click.

| Method | Path | Body → answer |
|---|---|---|
| GET | `/api/modals/{trigger}` | → `{"modal": view or null}`, after the core has handled the click (at most 20 s); the view without `callback_id` and `private_metadata` |
| POST | `/api/modals/{trigger}` | `{"values": {block_id: {action_id: "text or option value"}}}` → `{"ok": true}`; dispatches a `ViewEvent` as the owner |

The app shows the view's context and section lines, and its input blocks:
a text field (`plain_text_input`, multiline or not), a choice
(`static_select`) or a day (`datepicker`, at its `initial_date`: the day
control of Action requests, with the day in words under it). Save sends
the values. The server builds the
`ViewEvent` from the stored view: its `callback_id` and `private_metadata`,
and only the values of its input blocks, in Slack's shape (`{"value": ...}`,
`{"selected_option": {"value": ...}}` or `{"selected_date": "YYYY-MM-DD"}`).
A required field left empty, a text longer than 3,000 characters, an option
the view lacks or a day that is not an ISO day is a 400, and the window
stays open. A saved window closes (404 after); an unsaved
one is dropped after 30 minutes. A device on the relay below "all" may
not save a window, as it may not press a card button.

## Shadow mode (C)

`ShadowFrontend(primary, shadow)`:

- Attributes (`name`, `capabilities`, `limits`, `main_channel`, ids,
  `card_registry`, `registry`) come from the primary;
  `name` is `"<primary>+<shadow>"`.
- `start()` starts both; on start it mirrors the channel list it knows
  (main, sched, DM and the rooms from `archived_map()` that
  `room_filter` keeps; the bot keeps the rooms it made for the owner, so
  no other private channel reaches the web), then starts the history copy.
  `run_forever()` runs the shadow's server thread and the primary's loop.
- History copy (`backfill_days`, from `web.backfill_days`): on a daemon
  thread, for each mirrored channel, `recent_messages` over the window,
  then `thread_replies` per thread, each message mirrored quietly
  (`mirror_post`/`mirror_file` with `quiet=True`) under the primary's id
  and time, author `owner` for the primary's owner id and for a bot post
  whose id the web side recorded as the owner's input (`owner_posted`;
  its `**You (web):**` mark is dropped), else `bot`. A bot post that
  only starts with the mark stays the bot's. A card goes in as the text
  the primary shows. A quiet row has no event and never counts as unread, a
  stored row is left as it is (a second start adds nothing), and a row
  older than its thread's newest is left out, so a thread stays in time
  order. One `mirror_backfilled` event per channel that took rows; at
  most 5,000 messages; a read the primary fails ends that channel's
  copy. Live mirroring waits for the copy (up to 60 s), so the replies
  the bot posts on waking land after the history of their thread; an
  upload and the owner's web input never wait.
- Outbound: `post`, `update`, `react`, `unreact`, `post_card`,
  `update_card`, `replace_card_with_status`, `upload` call the primary,
  then mirror the result into the shadow with the primary's refs. A
  shadow failure is logged and swallowed; the primary's result is
  returned. `create_private_room`, `archive`, `unarchive`, `rename`,
  `set_description`, `invite` act on the primary and mirror the channel row.
- Reads (`thread_replies`, `recent_messages`, `channel_info`,
  `channel_members`, `archived_map`, `message_posted_at`, `download`,
  `permalink`, `room_url`, `mention`, `is_dm`, `dm_channel`,
  `prompt_strings`, `llm_tool_grants`, `publish_home`) go to the
  primary. `open_modal` goes to the shadow for a web click's trigger
  (Windows), else to the primary.
- Inbound from the primary: the composite wraps the primary's registry
  dispatch so an owner `InboundMessage` is mirrored into the shadow
  (`author = "owner"`) before the core handles it and a `channel_rename`
  renames the row; an `ActionEvent` and any other event pass through.
- Inbound from the shadow (the owner typed or clicked on the web): a
  message is first posted into the primary **as the bot** with the
  prefix `**You (web):** ` so it has a primary id and sits in the
  primary thread, then dispatched to the core as an `InboundMessage`
  with `user_id = primary.owner_id`, that primary id and thread key; the
  web row is stored under the primary id as `author = "owner"`. The web
  side keeps that primary id in `<store dir>/webchat-owner-ids.json`
  (mode 0600, the newest 5,000; `note_owner_post`, `owner_posted`): the
  history copy and `chat_read.py` take a bot post as the owner's only by
  this list, never by the prefix, which anything that posts as the bot
  could write. A click
  is dispatched as an `ActionEvent` whose `card` ref is already the
  primary's, and keeps its web trigger; a window saved on the web is
  dispatched as a `ViewEvent` with `user_id = primary.owner_id`. A file goes through `primary.upload` the same way. A room's
  rename or archive from the app goes to the primary (Rooms).
- Tests use two `MemoryFrontend`s (or a `MemoryFrontend` primary and a
  real `WebFrontend` on an ephemeral port) and assert both sides hold
  every post, update, card, status and reaction with the same ids.

`load_frontend` returns the composite when the chat block names a
`shadow`; `"frontend": "web"` returns a bare `WebFrontend`. A
command-line sender in an owner process gets the composite too, with a
writer-only web side (see CLI senders).

## CLI senders

Much of what the owner reads is posted from outside the bot process: the
morning briefing, the cron lanes' reports, the room posts, the uploads.
The store and the event streams live in the bot, so a sender writes the
store and the bot pushes what it wrote.

**Who runs what.** The bot (`ea-chat-bot.py`) runs as the owner from the
owner's code tree (`/opt` on a host install, the `bot` service in
Docker); it is an owner process (`owner_trust.is_owner_process`), and
its store is `<private_dir>/webchat.sqlite`, mode 0600 in the 0700
private dir. The cron lanes (`run-agent.sh`, `run-plugin.sh`) run as the
owner too: Claude runs inside them as `ea-bot`, and the wrapper posts its
output as the owner (`chat_alerts.post_to_chat`, then
`chat_notify.post`). Owner plugins, scheduled sends, the alert flush and
`chat/direct.py` are owner processes as well. The resident (`ea-bot`)
holds no chat credential and may not open the store: `chat_upload.py`
run as ea-bot stages its job in the outbox (`chat_outbox`, which serves
every front end), and the bot sends it through its own front end (the
composite, which mirrors it, or the web front end alone).

**The rule.** A command-line sender writes the store when it is an owner
process, so the store it computes is the bot's file and the user is the
bot's user. Any other process posts to the primary alone and logs one
warning per process: the store is the owner's, and the copy it could
open (`<ea_dir>/state/webchat.sqlite`) is one the bot never reads.

**The senders.**

- `chat.load_frontend(for_cli=True)` (chat_upload, chat_read, the room
  posts of chat_notify, `chat/direct.py`) returns the composite with the
  web side writer-only (`WebFrontend(..., writer_only=True)`): `start()`
  opens the store and nothing else (no HTTP server, no event stream, no
  pairing token, no channels made), and load_frontend calls it. The
  mirrors run as in the bot, under the primary's ids. A store that does
  not open is logged and the sender runs the primary alone.
- Standalone (`"frontend": "web"`), `chat_notify.post` and `post_as_bot`
  post each part into the store as the bot through the writer-only web
  front end, all parts of a post in one new thread, in the channel the
  `notify` entry names, else the EA channel (`main`), or for the
  `scheduling` key the Scheduling channel (`sched`) while the store holds
  it and it is not archived (`scheduling_channel_key` names that key
  while the web block's `sched` is on); the EA channel, the
  DM and the digest channel are made when the bot has not made them yet,
  and another channel must exist. A mail digest (`chat_notify.post_digest`,
  or `post` with a digest key) goes to the digest channel alone. A direct
  message (`chat/direct.py` `send_direct`) goes to the DM unless the
  `notify` map names a channel for `personal`; the notifier's own
  `personal` key keeps the EA channel as its default. A post about one
  mail conversation (`post` with `conversation_id`: the priority alert)
  goes into the thread that conversation already has in that channel (an
  earlier alert's, a briefing hand-off's; `preprocessor/item_threads.py`,
  owner-private, kept 14 days), and nowhere when that thread already
  carries the message; else it opens one and records it. A post held for
  quiet hours goes into the held digest as before. A process that is
  not the owner's posts nothing
  and says so. `chat_upload.py` in such a process stages its job in the
  outbox instead; the bot's drain finds the channel that holds a web
  thread key through the store (`WebFrontend.thread_channel`) and posts
  there when it is one of the owner's.
- Standalone, a scheduled direct message (`chat/direct.py`
  `schedule_direct`, which alert.py calls for a loud alert) is a row in
  `scheduled_posts`: the DM channel, the text and the moment. The bot's
  tail thread posts it in the DM as the bot, in a new thread, once it is
  due (`WebFrontend.post_due`), and the event goes to the open streams.
  The id it returns is the row's, which the ledger row keeps as
  `alert_scheduled_id`: `cancel_scheduled` deletes the row (False once
  it went out), and `list_scheduled` reads the DM's rows. The
  post carries no push of its own: alert.py queues the alert's push for
  the same moment (`web_notify`). The bot must be up to post it; one it
  was down for goes out when it is back. In a process that is not the
  owner's, `direct.frontend()` raises, so alert.py stages the alert for
  the owner's `alert.py flush`. `send_direct` posts as `chat_notify.post`
  does to the `personal` key.
- Not mirrored: a Slack webhook post (no message id comes back). Beside a
  web shadow, `chat_notify` posts to the EA channel (`ea-assistant`, with
  no blocks: the briefings and the cron reports) through the composite
  instead, with the bot's token, so they are mirrored; a composite that
  cannot be built or refuses the post leaves it to the webhook.

**The bot's side.** The serving `WebFrontend` runs a tail thread that
reads `SELECT MAX(seq) FROM events` every `tail_s` seconds (1) and hands
the events after the last seq it delivered to the open streams, in seq
order and with the payload as logged: the JSON the in-process path
sends. The bot's own writes go out at once; when another process logged
events before one of them, those go first, read back from the log. The
store keeps the last seq it handed on, so no event goes out twice (a
stream also skips any seq at or below its last). With no stream open the
new events are passed over: a stream that opens later replays the log.
The same thread then posts the scheduled posts now due: a plain read
finds none in the common case, and the due ones leave the queue in one
transaction before they are posted.

**SQLite.** One file, the default rollback journal and a 10-second busy
wait on each connection. Writers take turns, so the seqs commit in
order; the journal takes the database file's mode. A file id the store
mints (`f<n>`, standalone only) is inserted before the bytes take its
name, and minted again when another process took it.

**Permissions.** The bot and every sender that writes the store run as
the owner, so the 0600 store, its journal and `webchat-files/` need no
change. In Docker the bot and scheduler containers share the
`ea-private` volume. Standalone (`"frontend": "web"`), a command-line
sender gets the bare `WebFrontend`, writer-only, on the store its own
process computes; only an owner process's is the bot's (the senders
above check).

## The web app (B)

A single-page app, phone-first, installable (manifest + a service
worker that caches the static files only, never API responses).
No framework, no build step, no CDN; everything under `webui/`. The
service worker serves only files the bot signed (`sw.js` loads its code
from `bundle.js`; Code integrity, below).

Layout: Home with the one conversation beside it, under one top row
whose control names the list on show and opens the Projects menu (Home
beside the conversation, above). A
number in a badge, and in the page's title, is what waits on the owner; a
new message is a dot, or words on its thread's line (One number). A top-level message starts a thread; replying stays in it.

Words. Every string the person sees or a screen reader reads passes the
gym coach on a phone: the app says conversation, room, card, code, app,
"your own network" (the tailnet) and "away from home" (the relay), and
never channel, thread, session, context, specialist, ledger, lane,
relay, tailnet, Tailscale, bundle, manifest, token, origin, SSE, CSP,
payload, endpoint, frontend, PWA or standalone.
`test_every_string_the_person_sees_is_plain` scans each string literal
of `app.js`, `sw.js` and `bundle.js`, the page's text and labels and the manifest's
words; a literal that is code (one lower-case word: an id, a class, a
key, a route, an event name) or on its short `NOT_SHOWN` list is
skipped. Text the bot sends (messages, cards, its error answers, the
Settings rows) is the bot's. The app names the fixed channels by kind,
not by the bot's names, where it shows one (the top row's control and
Back's label): "Everything" (`main`; the box and the messages say the
assistant's own name), "Action
requests" (`dm`), "Scheduling" (`sched`) and "Mail digests" (`digest`),
and the rooms each by its name without the `ea-` prefix. The links keep
the channel id. The box of a conversation says "Message <the assistant>"
in the EA channel, "Message <name>" in a room and "Reply" elsewhere. The
top bar is "Top" to a screen reader, its control "Project: <name>"
and the menu it opens "Projects".

Each room has a color (the channel row's `color`): a new room gets one
of the first 24 of the grid (`web_frontend.ROOM_COLORS`) at random, and a
room from a store before colors gets one when the bot starts. A
project's menu (Home beside the conversation) gives it another: the grid
of colors (six columns, the greys last, the one in use pressed; a pick
saves it with `PATCH /api/channels/<id>` `{"color": "#RRGGBB"}`, which
takes one of `ROOM_COLORS` alone, and closes the menu). Rename puts the
name in a field with Cancel and Save; Save sends it with the bot's `ea-`
mark kept when the old name had it, and a refusal ("Another room has
that name.") stays under the field. Archive asks once: "Archive <name>?
Its conversations stay, and Projects lists it under Archived." with Cancel
and Archive. The answer's row redraws the control and the menu at once; the `channel`
event does in every other open app.

Rendering: the markdown subset above, escaped first; reaction chips
after the message, one per emoji with its count, the bot's marks and the
owner's own together, the owner's highlighted; cards as a bordered block with title, fields
(label: value), the body in a scrollable block, the quoted
thread collapsed under a toggle (a field's value, the body and the quoted
mail in the app's own typeface at the size of its text: a draft reads as a
letter, and only code is monospace), buttons for actions (the primary one
emphasised, cancel plain) and a dropdown per select; a `status` card
shows its final line and no buttons. Files render as a link with the
name and size, images inline.

Live updates: `EventSource(base + "/api/events")`, replay from the last
seen seq, reconnect handled by the browser. The dot in the header is on
while the stream is open, pulses while it opens or opens again, and turns
to "not connected" only once the stream has been down for ten seconds
(`setLive.grace`): a routine re-open (a restart of the bot for a deploy,
a stream the relay ended) is a reconnect, not an outage. Where the bot
runs the status light the dot leaves the top bar and the light shows the
same states (Status light). Through the relay
a page hidden for five minutes closes its stream and opens one again at
once back in view (docs/webchat-relay.md, For the web app). Composer: Enter sends,
Shift+Enter newline. Sign-in: on 401 show a field for the sign-in code
(the pairing token) that posts to `/api/pair`.

Drafts. The composer keeps a draft per place: a conversation (channel
and thread key), or a new conversation in a channel (the `+` route and
the channel's own route share it, since both post a new one). Leaving a
place keeps what was typed and the files waiting there; coming back puts
them back; a send takes out what it carried (the words, while they are
still as sent, and its files), and what was typed meanwhile stays. A new
conversation's draft moves with it to the conversation the send opens.
The composer moves to the new place in the same step that changes the
address (`goTo`: a link into the app, Back, New conversation, an
example, a notification's tap), not in the route that runs a moment
later, so words typed right after a tap belong to the place Send posts
to. The words of an edit are no draft: Edit puts the draft aside, and Cancel,
Escape or Send brings it back. A conversation with a draft has "Draft"
on its card. The browser keeps each draft's words and its files' names in
`localStorage` (`tacitus-draft:<channel>\n<thread key or +>`, the newest
50), so a reload or a reopened app has the words; a file's bytes live in
the page only, so after a reload the composer names the files to attach
again.

Attachments. The paperclip (several files at once), a file dropped on the
open conversation or on the composer, and a file or image pasted into
the field each add the file to the composer, as a chip with its name,
its size and a cross that takes it off; nothing goes out until Send, at
most 10 files to a message. A drop anywhere else in the app does nothing
(so a near miss never opens the file in the app's place); a digest
conversation, with no composer, takes none. Send posts the words and
every file waiting in one request to `/files` (one `file` part each, in
order, with the send's nonce), which the bot keeps as the text with the
first file and the others after it in the conversation, and the core
reads as one message. Through the relay a request carries at most 10 MB
(`RELAY_MAX_BODY`), so the app refuses a larger send there with a plain
note and keeps the files; on the owner's own network the bot takes 50 MB
in all.

Every call goes through one transport interface (`api(method, path,
body)`, `events(since, sink)`). A browser paired with the relay uses it
when the base path does not answer (off the tailnet, or on the relay's
copy of the app); the relay transport, the pairing link (`#tr2=`, and
`#tr1=` from before), "Add a device" (Settings, then Devices: "This
phone", "Another phone", which on the bot's machine offers "Phone not on
your network", and "A computer"), the "Set up this computer" screen of
the hosted copy, the code check on the relay's copy and the QR encoder
(`qr.js`) are in `docs/webchat-relay.md` (Pairing, and For the web app).

Settings. The top bar holds one Settings button, shown once the app has
started, with a dot on it where this browser could get notifications and
does not ("Notifications off" on hover). It opens a menu, a sheet docked to
the bottom on a phone, with a row per place, each with what it holds
under its name, in this order: Notifications, where `/api/me` says
`push`; Devices, where adding a device works from here (the rule the
"Add a device" dialog follows, docs/webchat-relay.md); Models, where
`/api/me` names the `routing` page and the copy is not relayed; How
Tacitus works, the welcome; and the Debug mode switch, where `/api/me`
names the `debug` page and the copy is not relayed (Debug mode). Under the rows a line says how this browser
reaches Tacitus now, with the dot: "Connected on your own network.", or
away from home through the relay's host, then with "Try my own network"
under it on the bot's own copy of the app (docs/webchat-relay.md, For the
web app); "Connecting" or "Reconnecting"
the same way while the stream opens; and, once it has been down past the
grace, "Not connected since <time>. Trying again" and how. Notifications and Models open
in the dialog as pages, with Back at the top left and Close at the top
right of every page; Back, or Escape on a page, returns to the menu with
the focus on the row it left, and Escape on the menu closes it. Devices
and How Tacitus works are dialogs of their own, so the menu closes first.

Notifications: the switch for this browser ("Notifications on this
phone", or "this browser" with a mouse; Notifications (Web Push), The
app); a line instead where it cannot be on (outside
the Home Screen app on an iPhone or iPad, a browser with no push, or
blocked in the browser's settings), which the menu's row says in short.
Then, where `/api/me` names the `notify` page and the copy is not
relayed (the bot saves settings only from the owner's own copy), a line
that says what the switches are for (what reaches the phone with the app
closed; cards, direct messages and alerts always do), three switches,
each with its line (Briefings: the morning briefing and the afternoon
update; Replies: an answer to something the owner asked; Rooms: an
answer in a project room), and "During quiet hours" with Hold until
morning (`queue`) or Send anyway (`send`). Each change posts its one key
to `/settings/notify` at once and redraws from the answer, with "Saved."
or the bot's reason under the section; after a refusal the section shows
what is saved. Last, "Where notifications go": each subscription from
`/api/push/subscriptions`, named by its push service's maker (Apple's
"An iPhone, iPad or Mac", Google's "Chrome or Android", Mozilla's
"Firefox", Microsoft's "Microsoft Edge", else "A browser") and the day
it was made, with Remove (`/api/push/revoke`); this browser's own row
(its endpoint's id, the sha256 the bot lists) says "This phone" or "This
browser" and has no Remove, since its switch is above.

Models opens on one choice, "Which AI does the work", with Claude and
Codex: the routing table's one switch for every task not set apart
(`hosted_default`; docs/model-routing.md, "The hosted model: one
switch"), from the answer's `simple` block. A tap posts the switch
alone (`{"hosted_default": "<model>"}`) at once and redraws the page
from the answer, with "Saved. The change starts with each task's next
run." or the bot's reason under the choice. It never sends a task's
value or a task's own pick, so a task set apart or on the owner's own
model stays where it is. With exactly one of the two set up (`ready` in
`simple.choices`), a line names the one that does the work in place of
the choice, whatever the switch says, and no control on the page offers a
model that is not set up. The choice appears by itself once a second one
is ("The models set up on this computer" in docs/model-routing.md).
Under it, "Private mail you opened" shows while the owner has opened a
kept mail thread to the hosted models (`opened_threads.WebSettings`,
`/api/settings/opened`, registered beside Home's page). Each row has the
subject and the other person as Home shows them (never one that the mail
only names), the day he opened it and Keep it private again, which calls the
hook of Home's own button (`Hooks.show`). A thread that a rule keeps on the
machine all the same reads "A kept message", and one with no records and no
item left "A mail conversation"; both have the button. A list that cannot be
read says why in its place. The page asks no mail service and no model,
cannot open a thread, and answers only a request that may press a card's
buttons. Models shows on the owner's own network alone, so away from home
the button is on the Home item only. While
custom settings are on (`simple.custom`: a task on the owner's own model
now, a task set apart, or with no switch set a task the tiers block puts
on the other model), `simple.custom_line` says so in one line with Open
Advanced under it.

Advanced, a disclosure closed each time the page opens, holds the rest:
a line that says what the values mean (each task runs on the owner's own
model, on Claude or Codex, or on Auto, which lets Tacitus choose, and a
task that can use both can be set apart from the pick at the top);
"Presets", a button for each preset with the one in force pressed (a
pressed one is sent alone on Save, `preset`) and "Save current as...",
which asks for a name in the browser's own box (docs/model-routing.md,
"Presets"); the local model's name and state; then one row per task with
Your own model, the task's hosted model by name (Claude or Codex) and
Auto, "Your own model" disabled under the chat floor's line on talking
with you and finding meeting times (a "?" beside a name the bot sends
`help` for, Reading your mail, Sorting mail and Writing replies, opens
what the task is in plain words under the row, and closes it on a second
press; on a touch screen its press area is 44px around a small circle);
under a task with a Codex route, "Hosted model" with Claude and Codex
and a line that says "Follows your pick at the top." or "Set for this
task." with Use default, which makes the task follow the pick at the top
again; under another, a line on what Hosted means there; a line on what
the task does, a line on the model it runs on now and why ("Now on
Codex. Auto picked Codex."), and the floor's line under a row a floor
holds (the values it refuses are disabled). Save, for Advanced alone,
posts the enabled choices (`tasks`; `hosted` only for a row whose own
model changed, `default` for one that follows the pick at the top again)
and redraws from the answer, with "Saved." or the bot's reason under the
rows.

The state of a conversation. Each thread's reply line, on its row,
carries a sticker for the thread's `state` (from the thread rows
and the `thread_state` event): "Needs you" filled in the orange (One
orange), "Waiting" in the ink, "Working" muted with a pulse (none under reduced
motion), "Done" muted with a check, nothing for `none`; the reason is the
card's `title` and the sticker's `aria-label`; a stale state's sticker is
muted and says how long it has waited ("Needs you · 9 days"), counted as
the bot ages the shelf: from the row's `state_at` when `state_by` is
`owner`, else from its `last_at` (or `posted_at`). In an open thread's
header "Done" (or "Not done" on a done thread) posts the owner's state to
`/api/threads/{ch}/{thread_key}/state`; the sticker changes at once and
follows the bot's answer and its event. A list read (the thread rows)
sets a thread's state unless the page learned a state for that thread
after the read was asked (an event, the owner's change, the bot's answer
to it). The order the page learned them decides, not `state_at`:
shelving a state keeps its `state_at`, so a read from before the
shelving event would otherwise undo it. Home lists the conversations
that wait on the owner as Answer needed items (Needs you is part of
Home).

The app teaches itself, for a first-day owner on a phone who reads no
docs. Its words (the welcome, New project and a new conversation's first screen) follow
Words, above. A welcome of three cards opens once per browser after the
channels load, and "How Tacitus works" in Settings opens it again: "Ask
in plain words" (type what you want done, the way you would text an
assistant, with three examples to tap), "Nothing goes out without you"
(a draft or a meeting waits with a Send or Create button, on Home and in
the conversation, and nothing is sent until the owner taps it) and "Home
and your projects" (Home lists what waits, with the conversation beside
it, and the name at the top left picks one project). Next, a swipe or an arrow key
moves; Skip, Done or Escape closes it, and closing it is what is kept.
An example puts its words in the conversation's box with its name
selected, so typing replaces it; it sends nothing. A new install's empty
conversation shows what to type and three asks to start from. New project (in the Projects menu,
shown only in a mode with rooms) asks what the project is
called, says in one line what a project is for, refuses an empty name
where it is typed, and posts `open a room for <name>` as the owner in a
new thread in the EA channel: the bot answers there, and
the room arrives as a `channel` event, a new colour. The digest channel
and the DM show their topics with no composer; a line stands in the
composer's place (in the DM: "Here you only tap buttons. To ask Tacitus
something, use the conversation.", with a link).

Keyboard shortcuts. Cmd+K, or Ctrl+K on Windows and Linux, opens Find or
ask from anywhere, the composer too; `/` outside a text field opens it
(the button carries `aria-keyshortcuts`), and in a field it types a
slash. Neither acts over another open dialog. Esc outside a text field
goes back to Chat from any other conversation or place. No key presses a
card's button: Send and Create stay a click or a tap.

Find or ask (Find or ask, above). "Find or ask" in the top bar (a
magnifier below 900px) opens a dialog: a field, then one chip per kind with its count, then the
rows under a heading per kind (Places, To-dos, People, Conversations,
Messages), five of each; a chip shows that kind alone, up to 30. A to-do
carries its state (Open, Waiting, Closed). The bot is asked 150 ms after
typing stops, and the places show at once. With nothing typed the box
lists the places and the conversations the app holds, those of Recent
first and in Recent's order once the app has read it (`recents`),
whatever list it read first. The arrows move, Enter or a click opens the row, Escape or Close
ends it; opened again, the box holds the words of the last look,
selected. On a phone the box is the whole screen.

A press shows. A touch screen has no hover, so what is under a finger
answers while the finger is down: a button, an icon and a menu's row, and
the things tapped most, which take the same pressed ground (`--hover`): a
row of Today, of Find and of Projects, the top row's control,
and a conversation's row on its reply line, which shows
its edge too since it lies on the page's own ground. Nothing changes at
rest, and a press on a card or a button inside a row moves only that.

The owner's own actions. On a message, "..." beside its time
(with a mouse, on hover or focus) or a long press (500 ms, held still, on
a touch screen) opens a strip: the five reactions, pressed when they are
the owner's, then Edit and Delete on the owner's own text message in its
first 15 minutes, and Copy. On a touch screen a message selects no text
(a code block does), so Copy is the way to take its words. A tap on one
of the owner's five in the chips under a message toggles it. Edit puts
the words in the composer under an "Editing your message" line with
Cancel, rings the message, holds the paperclip and hides the files
waiting (they stay with the draft); Send saves them
(`PATCH`), and what was typed before comes back; Cancel or Escape leaves
the message as it is. Delete asks once ("Delete this message? This cannot
be undone.") and the message then shows "You removed this message". A
refusal from the bot shows under the composer.

Dark and light from `prefers-color-scheme`. Keep the whole app under
~5,230 lines with the relay transport, the QR encoder, the code check,
the update through the relay, the per-phone card-button choice, the
Settings screen and its Notifications, the thread states with their stale
shelf, the teaching, the rooms' menus, the owner's own actions, the
drafts and the files that wait for Send;
readable by one maintainer.

Installing on a phone. The manifest (`display: standalone`, `scope` and
`start_url` `./`, so the base path with its slash, since the page links
the manifest by relative path) names 192 and 512 icons and a maskable 512
whose glyph keeps inside the 40% safe circle; `apple-touch-icon` is an
opaque 180×180 PNG. The mark is one drawing, `favicon.svg`: three shapes
in a 512 box, which are a black ground, a cream capital T and an orange
full stop. The T is one outline: as a bar and a stem that overlap, a
browser draws a lighter tick above the stem. The four PNGs are that
drawing at their sizes, black to the corners; the maskable one is the
same picture, since the whole mark keeps inside the safe circle. The
browser tab, the welcome's first line and the Sign in heading show the SVG itself. The head carries the
`apple-mobile-web-app-*` tags
(status bar style `default`, so the clock stays readable in both themes),
a `theme-color` per scheme matching the header (the ground), and a viewport with
`viewport-fit=cover` and `interactive-widget=resizes-content`. The top
bar, Home and the composer pad by `env(safe-area-inset-*)`.
There are no startup images: `app.css`, the first stylesheet, paints the
background before anything else (inline style is outside the CSP), and
the manifest's `background_color` is the dark theme's. Outside the
installed app (`navigator.standalone` false on iOS, `display-mode:
browser` elsewhere) a line at the top of Home says how to install: on
iOS Share, then Add to Home Screen; in Chrome an Install button for its
`beforeinstallprompt`. Settings has an "Install as an app" row that is
always there, whether the line shows or not: the same Install button
where the browser offers its prompt; else the steps in that browser
(`howToInstall`: Chrome's menu, then Cast, save, and share, then
Install; Edge's Apps; Safari on a Mac, File, then Add to Dock; on an
iPhone or iPad, Share, then Add to Home Screen; Firefox, which installs
no apps, says to open the page in another browser); and "Already
installed" in the installed app. Hiding the line lasts 30 days; `localStorage` keeps the
time it was hidden, the thread filter, that the welcome was closed, the
channel list's width, the connection notes for `/api/diag` and the
drafts' words with their files' names (Drafts, above), and nothing else.
A link into this app opens in it, in place, as its `#/`
route: a link whose path is the base path of an address the app knows for
itself (this page's, the bot's `public_url` from `/api/me`, which the
bot's links carry, and the relay's copy of this browser's pairing),
absolute or a path, with a `#/` route and no query (`ownRoute`). So the
website's copy and a page on the bot's machine route the bot's links in
place too. Any other keeps `target="_blank"`, so the installed app hands
it to the browser. On iOS
the keyboard shrinks only the visual viewport: the app sets its height
from `visualViewport` (not while zoomed in) and keeps the thread at its
newest message while the pane shrinks; the keyboard counts as up only
while a text field has the focus (or had it in the last second) and the
visual viewport is plausible, and the pane that holds the field then takes
the screen (Home beside the conversation, A short screen). The page does
not overscroll, so no pull-to-refresh.

## Implementation notes (A)

What `botcore/botcore/chat/web_frontend.py` does where the contract
leaves a choice. Additive only: no field, route or key above changes.

**Channels and ids.** Standalone, the EA channel is `main` (name `ea`),
the DM is `dm` (name `dm`) and the scheduling channel is `sched` (name
`Scheduling`), made on start like the other two. `sched_channel` names
it, so the core runs it as its scheduling channel: the proactive
scheduler opens a conversation there for each scheduling request found
in mail (`preprocess.write_proactive_queue`, which writes the queue
when `ea_config.web_sched_on` says the channel is on), each thread is
one session on `prompts/CLAUDE-scheduling.md`, and a Create or Send
card a turn there stages goes to the DM with a pointer in the thread.
`"sched": false` in the web block turns it off: `sched_channel` is
"", a row made before is archived with its threads, and scheduling
requests wait in the EA channel. In shadow mode the web front end makes
none of these channels and its own `sched_channel` is ""; the
composite gives the primary's, and the mirrored scheduling channel is
the store's channel of kind `sched`. Rooms
are `r<n>`, files `f<n>`, messages `w<seq>`, threads `t<seq>`. A channel
row also carries `description`, and its counts (`unread`,
`unread_threads`, `as_of`) are the bot's, per thread (Unread); no GET
moves a read mark. `thread_channel(key)` names the one channel that holds a
thread key or message id (None for none or several), for a caller that
has the key alone (the bot delivering a staged job).

**Redirects.** A store that took in history kept under other channel
ids holds it under the web chat's own ids, with the thread keys and
message ids as they were. The `meta` row `channel_redirects` maps each
old channel id to its new one. `WebStore.canonical` reads it; the API
routes and the front end's verbs (`post`, `post_card`, `upload`,
`react`, `update`, `replace_card_with_status`, `thread_replies`,
`room_url`, `archive` and the rest) take an old id as its new one, so a
reference the core kept (a card's `ea_channel`, a session row) still
lands.

**The digest channel.** Standalone, the mail digests have a channel of
their own: id `digests`, name "Mail digests", kind `digest`. The
notifier makes it with the first digest (the mail the gate kept from
Claude, the list and admissions digests, a briefing preview), each post
in a thread of its own (`chat_notify.post_digest`). The briefing's chat
reader (`chat_read.py`) never reads a channel of kind `digest`, so what
the remote model read for the owner alone never reaches a Claude lane.
The bot answers no message there: it is not the EA channel, the DM or
a registered room, and the app shows no composer in it (The web app). In
shadow mode the digests go to the primary (on Slack, the `mail-digest`
webhook), and the web chat does not mirror them.

**Thread list.** Threads come newest first by their first message. Each
item is that message with `reply_count` and `last_at` (the thread's
newest post); `before=<seq>` is the smallest first-message `seq` the app
holds, and the page holds the threads that opened before it.

**Times.** A new row's `updated_at` equals its `posted_at`; an update, a
card update and a status line raise it, a reaction leaves it. The app
keeps the row with the larger `updated_at` and reads a row whose two
times differ by 2 seconds or more as an edit, not as new.

**`/api/me`** also returns `base_path`.

**Text.** The bot's text (`post`, `update`, `mirror_post`,
`mirror_update`, an upload's comment) is converted with
`chat.text.mrkdwn_to_markdown`. Emoji shortcodes keep their Slack
names, the vocabulary reactions use; the app also reads the other common
names for the same emoji. The owner's text is stored as typed. A `status` row's text is the
core's status line as written (Slack mrkdwn), which the app renders as
card text. A card is stored as it is: its strings come from the model
and from mail, may hold the inert-span sentinels U+E000 and U+E001
(`card_text.inert`; the span between them is literal text), and are
never markup.

**Card clicks.** The `value` the core receives is the one stored with
the card; a `value` from the browser is ignored. For a select,
`selected` must be one of the card's option values. A click on a card
already replaced by its status line is a 400.

**Auth.** The `Tailscale-User-Login` header counts only when
`tailscale_login` is set, `trust_tailscale_header` is on, the peer is
loopback and the peer's socket is tailscaled's (Identity and auth).
`start()` writes the pairing token file (mode 0600) when there is none,
then checks it. The cookie's `Path` is `base_path`. Pairing reads at
most 1 KiB, and one attempt runs at a time (a wrong token waits
`pair_delay_s` under the lock; a request that waits 10 s for the lock is
a 429). Errors are 400, 401 and 404; 409 for an owner's edit or removal
past its window; 421 for a wrong `Host`; 403 for another site, a POST,
PATCH or DELETE without this app's `Origin`, a change to a message not
the owner's, and a card action, push subscription or revoke from a device paired on the relay's origin
below `"all"` (`X-Tacitus-Relay-Cards: deny`), and a relayed request
(`X-Tacitus-Relay`) to `/api/pair` or `/api/relay/` outside the relayed
owner routes; 429 for pairing; 503 when the relay cannot open a pairing
or take a handoff; and 500 for an unexpected failure.

**Bodies.** A body has a `Content-Length` of digits only, or is chunked
(no other `Transfer-Encoding`): each chunk size is 1 to 8 hex digits, and
a chunk that would pass the route's limit is refused before it is read.
An error answer reads at most 64 KiB of an unread body (1 KiB on the
pairing route) and leaves a larger one unread.

**Event stream.** The stream opens with `retry: 3000`. With neither
`Last-Event-ID` nor `since` it sends only new events; with both,
`Last-Event-ID` wins. A seq beyond the log's end (a store that was reset)
replays nothing and the stream goes on from the end. A stream that
falls 2,000 events behind is closed, and the browser reconnects with
`Last-Event-ID`. Events are kept 14 days.

**Static files.** `webui/` is served with `Cache-Control: no-cache`. An
HTML page carries `Content-Security-Policy` with `script-src 'self';
style-src 'self'` and `form-action 'none'` (no inline
script, no inline style, nothing from another origin; with a relay
configured, `connect-src` also names the relay's origin, so the app can
reach the relay when this server cannot be reached). Every answer,
static or API, carries `Cross-Origin-Resource-Policy: same-origin`. `<base_path>`
answers 301 to `<base_path>/`. A path whose last part has no extension
serves `index.html`. With no `webui/index.html` a placeholder page
answers. `botcore/pyproject.toml` ships `webui/*` as package data.
`<base_path>/manifest.sig.json` is not a file: the bot writes the signed
manifest of `webui/` at start (Code integrity), and a file of that name
on disk is never served.

**Files.** A file kept here has its `id` and the `url`
`<base_path>/api/files/<encoded id>`; a mirrored file kept only on the
primary has an empty `id` and the primary's absolute `url`.
`GET /api/files/{id}` answers with `Content-Disposition: attachment` and
`Content-Security-Policy: sandbox`; an `<img>` still renders it. An
upload is at most 50 MB in all and 10 files (`MAX_UPLOAD_FILES`); message
text at most 20,000 characters. Standalone, each file of an upload is a
row of its own (`f<n>`, `w<seq>`), the first with the text and the thread
it names (or a new one), the others in that thread.

**A file named in a reply.** The assistant writes a file's full server
path in its reply, and the bot attaches the file below it
(`preprocessor/reply_files.py`). In the app a path in a bot message whose
last part is the name of a file the bot posted later in the same thread
reads as that name, a link that scrolls to the attachment and focuses its
link (`fileNames` in `app.js`; a code span that holds only the path
becomes the link). A file that arrives after the reply draws the reply
again. The text the store keeps, and the model reads, is unchanged; a
path with no attachment and the owner's own messages stay as written.

**Links the core writes.** `room_url` is `<site>/#/<channel>` and
`permalink` is `<site>/#/<channel>/<thread_key>/<msg_id>`, where site is
`public_url` or `base_path` and each part is URL-encoded. The app can
route these hashes. `mention` is `[#name](room_url)`.

**Prompt wording.** `platform` is `Tacitus web chat`, with no article:
the prompts use it as an adjective ("a real-time {platform} message").

**Shadow mode hooks (for C).**

- Set `web.inbound` before `web.start()`; `start()` makes the standalone
  channels only when `inbound` is None.
- `inbound(ev)` receives an `InboundMessage` or an `ActionEvent` and runs
  under the frontend's dispatch lock. The message has `msg_id` "",
  `user_id` "owner", `thread_key` None for a new thread (else the stored
  key, which is the primary's), `is_dm`, and `raw` `{"source": "web"}`.
  An upload also has `subtype` "file_share", `files` [FileRef(name,
  mimetype)], one per file in order, and `raw["paths"]`, a temp file per
  file holding its bytes (`raw["path"]` is the first), deleted after the
  call; the composite uploads each to the primary under one post and
  writes the rows `<id>`, `<id>:1`, ... with their bytes. For a message or an upload `inbound` returns the
  primary's `MessageRef`; the browser gets the row stored under it. When
  the composite has not mirrored that row, the web frontend stores it
  (author owner). For an upload whose stored row has no bytes here, it
  keeps them under the row's file id, or under `<channel>:<message id>`
  when the row's file has none. A click's `card` ref is the stored one; its return
  value is ignored.
- Mirror the owner's text without the `**You (web):** ` prefix.
- `mirror_file(ref, file, author="bot", *, path=None, text="")`: `path`
  and `text` are optional keywords; with `path` the bytes are kept under
  `file.id` and served from `/api/files/`; without it the stored file has
  no id and its link is `file.url`, which should be absolute.
- `mirror_post`, `mirror_update`, `mirror_card`, `mirror_card_status`
  and `mirror_file` return the stored message JSON, `mirror_channel` the
  channel row, `mirror_reaction` True when the message is stored. A
  mirror into a channel not yet described makes a placeholder row (kind
  `room`, name the id) that `mirror_channel` corrects.
- Keywords for the history copy: `mirror_post` and `mirror_file` take
  `quiet=True` (a history row: no event, `history` 1, None returned for
  a row stored already or older than its thread's newest).
  `mirror_channel` takes
  `description=`; None keeps the stored one. A store from before the
  `history` column gains it on open, its rows all live ones.
- `stop()` stops the server and the tail thread and closes the open
  streams; `url` is the loopback URL with the base path.

## Notifications (Web Push)

`botcore/botcore/chat/web_push.py` sends a notification to every browser
that turned on the **Notifications** switch in the app's Settings, also with
the app closed. It needs the `cryptography` package (installed with msal); without
it `/api/me` says `"push": false`, Settings has no Notifications and nothing
else changes. No other dependency.

**What is pushed.** One module decides for every new bot message
(`botcore/botcore/chat/web_push_policy.py`, called from `post` and from
`mirror_post` for a new row by the bot); a card and an alert push on
their own:

| What | Push | Urgency | Quiet hours | Switch |
|---|---|---|---|---|
| A new card that waits for a press (`post_card`, `mirror_card` for a new row) | "A card to tap" and the card's title | high | at once | none |
| The day's new reply blocks (`_reply_blocks_up`, inside `one_push`) | one push: "Cards to tap" and "N replies wait for you." (N counts the blocks up already too), opening the newest block under its thread's tag; one block alone is its own card push | high | at once | none |
| One list: a Home item that first needs the owner, where its card would have posted (`_home_push`: the day's replies, a close proposal, a case's card) | "Home" and "N replies wait for you.", "This looks done." or the card's title; tag `home`, opening `#/home`; once per item | high | at once | none |
| A bot message in a `dm` thread a notifier opened (`thread_origin`: a direct message, a key `web.notify` routes to the DM, the relay's notice of a new device or a handoff, origin `relay`), or the answer in a DM thread the owner wrote in (once per turn) | "Tacitus" and the first line | high for a direct message (`send_direct`, origin `personal`), else normal | at once | none |
| The opening of a morning briefing or an afternoon update in the EA channel: a thread a notifier opened (`thread_origin`), the owner never wrote in, whose first three lines carry the title (Home off, or Home not running) | "Your morning briefing is ready" or "Afternoon update", no body | normal | waits | `briefings` |
| A morning briefing or an afternoon update handed to Home (`chat_notify`, Home) | "Your morning is ready" and "Tap to see your day.", or "Your afternoon update is ready" and "Tap to see what is left today."; tag `home`, opening `#/home` | normal | waits | `briefings` |
| The bot's answer in a conversation the owner wrote in, outside the DM and rooms (the EA and scheduling channels): the owner's newest message there is newer than the bot's previous answer (a message, a file or a card), and no card that conversation asked for in another one (the DM; the `card_link` table) was posted in the two minutes before (`CARD_QUIETS_S`: the card's push covers both) | "Tacitus replied" and the first line | normal | waits | `replies` |
| The same in a project room | "Tacitus replied in" and the room's name, then the first line | normal | waits | `rooms` |
| A loud alert: `chat.direct.web_notify` (alert.py, next to the direct message; page_watch.py; the weekly usage tip at normal) | "Tacitus" and the first line | high | at once (a scheduled alert waits for its moment) | none |

The switches are the owner's, in the app's Settings (Notifications) or
the `notify_push` block (Config). A push goes out only when something
first needs the owner. Never pushed: a note of something already done (a
card with `undo`: the auto-close note "Done: ..." with Not done), the
bot's own lines in Action requests (a reply turn's progress and result
lines, a result its card already shows, the notice of dates set for
letters, the Edit pointer; what needs the owner there is a card, which
pushes), a line posted inside `quietly()` (the result of a press, in the
conversation that asked for the card), a digest (a channel of
kind `digest`), a notice in a thread
the owner never wrote in (outside the DM), the "Still need this?" nudge,
a progress line (`:hourglass_flowing_sand:` or `:hourglass:` first, the
bot's "Still working..." heartbeat), a pointer to a card in the DM (the
card pushes), a file, an edit, a card update, a status line, a reaction,
the owner's own message. A card's push never shows a field, a line or the
body: they hold addresses and mail text, and a notification shows on a
locked screen. A card that lives in its conversation (Home, One list,
"Where you answer: in the conversation") pushes the same way, once, under
that conversation's tag, and its link opens the conversation on the card;
on the device its notification takes the place of the reply's, which has
the same tag, so one notification shows the card's title. There the reply's
own push waits `CARD_FOLLOWS_S` (8 seconds) in the push queue under the
conversation's tag (the worker wakes for it, `web_push.Pusher.wake`), and
the card's push drops it (`_card_notify`), so the phone buzzes once; a reply
with no card pushes when the wait ends, or not at all when the owner read
it meanwhile. A revision drawn
in place and its status line push nothing. The text loses its emoji shortcodes and Markdown marks
(`web_push.plain_line`); the title is at most 120 characters and the body
240.

**Payload.** JSON `{"title", "body", "url", "tag"}`, with `close` (the
tags no clear reached in that browser, What the iPhone gets) when it has
any, encrypted to the
subscription (RFC 8291, `aes128gcm` of RFC 8188, one 4096-byte record),
padded after the delimiter to a multiple of 256 bytes.
`url` is the message's web permalink (for `web_notify`, the `url` it is
given, such as a weekly tip's thread from `chat.direct.web_thread_url`,
else the app's start page); `tag` is `<channel>/<thread key>`, so the
device keeps one notification per thread and a new one alerts again.
TTL is one hour.

**Rate.** At most one push per thread in two minutes, counted apart for
`high` urgency, so a card is never held back by a message push in its
thread (`Pusher.notify`); the thread's tag makes a later push replace the
notification on the device.

**One text, one push.** A direct message on the web chat alone is a post
in the DM, which pushes, and alert.py and page_watch.py push the same
text through `chat.direct.web_notify`. A bot message's push and
`web_notify` pass `dedupe`: `WebFrontend.notify` drops a push that goes
now when another `dedupe` push of the same text went in the last ten
seconds, from this process or another (`web_push_policy.fingerprint`: the
line the notification shows, letters and digits only, in the store's
`push_sent` table). The first one stands, so the alert arrives once, at
high urgency. A card and a plain `notify` never take part.

**A conversation done with anywhere clears its notifications everywhere.**
Four things clear a thread, all the same way (`WebFrontend._clear_thread`):

- The owner's message in it, typed in the web app or mirrored from the
  primary in shadow mode (`WebStore.on_owner`, which the store calls for
  every live owner row it inserts; `_owner_wrote`).
- A page of the app that shows it, on any device, with notifications on
  there or off (`/api/push/seen`, below).
- Its card settled: a card that becomes a status line because the owner
  pressed a button in the web app or on the primary, or the bot retired
  it (`replace_card_with_status`, and `mirror_card_status` in shadow
  mode; `_card_settled`). A card's push goes under its own thread's tag,
  so that is the tag cleared. Only the change from card to status
  clears: a status that changes again ("Sending...", then "Sent") leaves
  alone a message the bot posted in the thread meanwhile.
- The owner's Done on it, Done (N) too
  (`POST /api/threads/<channel>/<key>/state` with `done`; Waiting and
  Not done clear nothing).

The bot drops the push queued under the thread's tag and sends
`{"type": "clear", "tag": "<channel>/<thread key>", "title"}` to each
browser that is owed one. The `push_shown` table records each push
delivered under a tag, per subscription, with the title, the line and the
address its notification showed and opens (`Pusher.send_all`, on a 2xx
from the push service), one row per push; a clear takes the thread's open
records (`push_shown_take`) and marks them done, so a browser is owed a
clear only when a push under the tag reached it since the thread was
last cleared, and a newer push under the tag marks the older one done. A
thread that notified nothing gets no clear. A push that is on its way when
the thread is cleared (in the worker's queue, or being sent, up to ten
seconds for each browser of a slow push service) is in no table yet, so
the worker keeps a note of it (`Pusher.cleared`): it goes to no further
browser, and the one it was being sent to gets the clear right after it,
also when that browser's own page showed the thread meanwhile.
When it went to none, the thread's next push is not held back by the
two-minute window. A message the bot posts after the clear pushes as
always, and a clear that is sent after that push leaves its notification
alone. A settled card stops no push of a later message that is on its
way: the card that replaces it is posted first. When the two-minute window
refused the new card its own push, the old card's push that is on its way
stands for both and goes out. The rows stay two weeks after
they are done (`PUSH_SHOWN_KEEP_S`; `WebStore.pushes_shown` reads them),
so a report of a notification can be traced to what was shown, where and
when. Before, a clear or the page showing the thread deleted the record,
so the table held only the clears still owed and was empty once every
thread had been seen: the notification of a morning could not be found
again by noon.

A notice about a thing is not delivered, or is withdrawn, once the thing
is settled: a push held for the end of quiet hours under a thread's tag
is dropped when the owner reads the thread or a card in it settles (a
sent draft's "The draft is ready." never goes), and Today's own held push
(the briefing on Today alone) is dropped when Today shows on any device
(`web_seen`, tag `home`). A tap lands on the things a push names: a
card's push opens the card in its conversation, a Today push its rows
(`#/today/<names>`), the briefing's push its text (`#/home/<agent>`), a
reply's push its thread.

A page shows a thread when the page is in view and the thread is open in
it. On opening the thread, on coming back into view, and five seconds
after something arrives for the thread in view (a push here: the worker
posts `{shown: tag}` to the app's pages; with notifications off here,
the message on the event stream), the page closes the thread's
notifications in its own browser and posts `/api/push/seen` with the
tag. The bot owes that browser (its `endpoint`, when it has
notifications on) no clear for the thread, and clears the thread on
every other browser: a thread read on the computer stops notifying on
the phone. Something that arrives while the page does not have the focus
(`document.hasFocus()`: a screen left on) is not the owner reading: the
page then posts `elsewhere: false`, which drops this browser's own record
alone, or with notifications off nothing at all, and the phone keeps its
notification. The five seconds are Firefox's: it counts a push whose
notification is gone within three seconds as one that showed nothing.

An alert's push names no conversation: its tag is `alert:<ledger id>`
(alert.py) or `watch:<id>` (page_watch.py) and its url the app's start
page. When it goes or is queued, the `push_alert` table keeps the text it
shows (`web_push_policy.fingerprint`) under its tag. Each clear of a
thread also clears each alert whose push reached a browser since and
whose text a bot message of that thread carries (the DM post of the same
alert: on the web chat alone a scheduled alert's post goes up in the DM
with no push of its own while the alert's push goes under its tag),
after the thread's own clear and by the same rules; an alert still
queued stays queued. A page that shows the thread closes only the
thread's own notifications, so its browser gets the alert's clear as
well. Each clear also has a budget (`push_clears`): at
most one per subscription in ten minutes (`CLEAR_GAP_S`) and twenty in a
day (`CLEAR_DAY_CAP`). A clear past it is skipped, and a
`web chat diag:` line in the log names the push service and the reason
(`gap`, `cap` or `safari`). A browser that gets no clear for a tag
(skipped, on Apple's push service, or a clear that failed or was held
back) keeps the tag as unclosed (the `push_unclosed` table): the next push
or clear to that browser carries it in `close`, and the app's sweep closes
it when the app opens (both below). The two-minute window holds: an
answer right after the reply does not buzz again. The app drops the
thread's unread count when the owner's message arrives on the stream,
also with the thread closed, as the bot counts it (Unread).

**What each browser gets on a clear.** Every browser expects each push
to show a notification (`userVisibleOnly`), none counts a notification
closed in the push handler as one shown, and each punishes a push that
shows nothing in its own way. Chrome and Edge (Google's and Microsoft's
push services) count the app's notifications still open when the push
event ends, need none while a window of the app is in view, and
otherwise spend a small budget earned by use of the site; past it they
show their own "This site has been updated in the background". Firefox
looks three seconds after the push for an open notification of the site
and, with none, spends a quota of at most 16 that ends the subscription
at zero; a visit to the site refills it. Safari (Apple's push service,
the iOS Home Screen app too) counts each push in which the worker calls
no `showNotification`, and after three in the subscription's life
removes the site's subscriptions. So the worker closes the thread's
notifications and then asks `clearPlan` (the worker's code, `bundle.js`): on Chrome and Edge
it shows nothing when another notification of the app stays open or a
window of it is in view, on Firefox when another stays open, and
otherwise it shows a silent notification under the thread's tag, titled
as the thread's notification was, with the body "Done.", which closes
itself eight seconds later, after the moment each browser counts. Apple's
push service (`web.push.apple.com`, `web_push.NO_CLEAR_HOSTS`) gets no
clear at all: three clears would cost the subscription.

**What the iPhone gets.** The Home Screen app's subscription is on
Apple's push service, so a notification there stays until one of these
closes it; nothing closes it in between:

- The next push to the phone, in any thread. It carries the tags no
  clear reached there (`close`), and the worker closes them once it has
  shown the push's own notification, so the push still shows one, as
  WebKit requires. It never closes the tag it shows.
- The app opening, or coming back to the screen. The page asks the bot
  for the tags (`POST /api/push/unclosed` with its endpoint) and closes
  their notifications (`getNotifications`).
- A newer push under the same tag, which replaces that notification.
- Opening that thread in the app.

The `push_unclosed` table keeps a subscription's tags, at most 32, newest
first (`web_push.UNCLOSED_CAP`), each for three days
(`UNCLOSED_KEEP_S`); they go with the subscription. A push carries at most
16 of them (`CLOSE_CAP`), newest first, and only as many as keep its
payload within 3,000 bytes (`MAX_PAYLOAD`, which pads to 3,072, a body
of 3,174 inside the push services' 4,096). The tags a push carried go
once the push service accepts it, the sweep's go once the bot answers,
and a tag's record goes when a newer push under that tag is accepted or
a page shows that thread, so a close never reaches a newer notification.
The same holds for a browser past its clear budget: its skipped tags ride
on its next push or clear. A push that the push service holds for a
phone that is off and then drops (the one-hour TTL) takes its tags with
it; the sweep then has nothing to close.

**Quiet hours.** With `notify_push.quiet` `"queue"`, a briefing's or an
answer's push waits in `push_queue` until the owner's quiet hours end:
the host sets `quiet_until` (`chat.quiet_until`, from
`quiet_hours.quiet_end`, the same window that holds the notifier's posts;
`only_when_traveling` applies). The queued row names its message
(`channel`, `seq`), and the worker drops it at its moment when the owner
has read that message since (the channel's floor, its thread's read mark
from any device, or a later message of the owner's in its thread, as
`unread` counts), so a conversation read at night does not buzz in the
morning. A hook that fails sends the
push at once, as a chat post does when the quiet-hours gate fails.

**VAPID.** The key pair (P-256) is made on first use in
`<store dir>/webchat-vapid.json`, mode 0600; when two processes race, the
first file stands. Each push carries `Authorization: vapid t=<ES256 JWT>,
k=<public key>`; the JWT's `aud` is the endpoint's origin, `exp` twelve
hours ahead, `sub` the web block's optional `push_subject` (a `mailto:`
or `https:` URL), else the project's URL, so the tailnet host name does
not go to the push services. A replaced key file breaks the browsers'
subscriptions: the app drops one made with another key at start, and the
owner turns the toggle on again.

**Subscriptions.** The `push_subscriptions` table (`endpoint` primary
key, `keys` JSON, `created_at`, `last_ok`, `failures`), at most 20 (the
ones longest without a delivery go first). `subscribe` takes only an
https endpoint on a known push service, by exact host
(`web_push.PUSH_HOSTS`: `fcm.googleapis.com`,
`updates.push.services.mozilla.com`, `web.push.apple.com`; and
`PUSH_HOST_PATTERNS`: `jmt<n>.google.com` and one name under
`notify.windows.com`), with a P-256 key and a 16-byte auth secret; the
bot follows no redirect, so a browser cannot steer it to another host.
Each row also keeps `last_seen`, the last time the app posted it. Before
a send, a list or a subscription, `Pusher.prune` drops every row when
the pairing token's hash differs from the one the store recorded (the
`meta` table; the first hash a store sees is recorded with its rows
kept, and a process that cannot read the token changes nothing), and
each row the app has not posted for 30 days. A request the relay marks `X-Tacitus-Relay-Cards: deny` (a device
paired through the relay's origin below `"all"`) is refused with 403: the
relay serves that page's code, and a subscription outlives the pairing.
On sending, 404 and 410 drop the subscription, 429 holds that endpoint
for its `Retry-After` (60 s by default), and any other failure raises
`failures` and is logged with the host only, never the endpoint path.

**Sending.** `WebFrontend.notify(title, body, url, tag, *, urgency, at,
wait, dedupe)` never raises. The push worker thread (`start()` starts it,
`stop()` ends it) sends queued pushes. `at`, a Unix time ahead, puts the
push in the `push_queue` table under its tag (a later one with the same
tag replaces it; `cancel_notify(tag)` drops it); the worker looks every
15 seconds, claims due rows in one transaction, and drops one more than
the TTL late. `wait=True` sends before returning: alert.py's process
builds the web front end (`chat.load_web_frontend`, not started) and
sends or queues through it, and does nothing when the chat block runs no
web front end or its store does not exist. A queued alert therefore goes
out while the bot runs. On the web chat the alert's post waits in the
store as well (`scheduled_posts`, CLI senders), so both go
out from the bot. A writer-only copy (a command-line sender, which exits
next) sends a message's or a card's push before `post` returns, so it is
out before the process ends.

**The app.** The switch is on the Notifications page of Settings, shown
once `/api/me` says `push`. Under it, "Where notifications go" lists the
subscribed browsers (by the push service's maker, and the date) with a
Remove button each; this browser's own row has none, since it has the
switch. Turning it on calls
`pushManager.subscribe({userVisibleOnly: true, applicationServerKey})`
straight from the tap (Safari asks for the permission only then) and
posts the subscription; off unsubscribes on both sides. At start the app
posts a subscription the browser already holds, so a reset store learns
it again. iOS delivers Web Push only to the app added to the Home Screen:
where `navigator.standalone` is `false` (iOS Safari) the install line on
Home and the Notifications page say so. The worker (`bundle.js`) shows each push (`showNotification` with the title,
body, icon, tag and `data.url`) and on a tap focuses the app's window last
in front and navigates it to the url, else opens one; a window that
`navigate()` cannot move gets `{open: url}` as a message and routes to it
when it is one of the app's routes (`ownRoute`, as a link). A url outside
the app's scope opens the app at the url's `#/` route (a push's url is a
link on the bot's own address, and this copy may run at another), and one
with none at the app's start page.

## Code integrity

End-to-end encryption in a web page protects only against parties that
do not deliver the page's code (docs/webchat-relay.md, Where the app's
code comes from). So the bot signs the app it serves, and the phone
checks the code it runs against that signature: the pattern of WhatsApp
Web's Code Verify. The check lets a copy of the app from another server
(the relay's) run only when each of its files is the one the bot signed.
Its limits are at the end of this section.

**The manifest.** At start, and on `WebFrontend.refresh_bundle()`, the
bot hashes every file under `webui/` (`web_bundle.Bundle`) and signs the
list with an Ed25519 key. The served document:

```json
{"manifest": {"v": 1, "files": {"app.js": "<sha256 hex>", "index.html": "<sha256 hex>"},
              "built_at": 1793400000, "key": "<Ed25519 public key, base64url>"},
 "signature": "<Ed25519 over the canonical manifest, base64url>"}
```

- The canonical manifest is its JSON with the keys sorted at each level,
  no spaces, UTF-8 (`relay_crypto.canonical_json`). `bundle.js` writes
  the same bytes. The signature is over these bytes.
- The **bundle hash** is the sha256 of these bytes, in hex. A pairing QR
  code carries it, and a phone attests it.
- `files` names each file under `webui/` by its path there. It leaves
  out a dotfile, a link that leaves the folder, a path with a character
  other than `A-Z a-z 0-9 . _ -` and `/`, and `manifest.sig.json`.
- `files` also names `headers.json`, which the bot writes: the security
  headers that the app's page is served with, as canonical JSON with the
  header names in lower case (`WebFrontend.page_headers`,
  `web_bundle.headers_file`):
  `{"index.html": {"content-security-policy": "<the page's policy>",
  "cross-origin-resource-policy": "same-origin", "referrer-policy":
  "same-origin", "x-content-type-options": "nosniff"}}`. The policy is the
  install's (`connect-src` names the relay), so the bundle hash changes
  with it. A file of that name under `webui/` is left out. The headers are
  a file and not a field of the manifest: a phone that runs an earlier
  release checks the manifest's shape exactly (`v`, `files`, `built_at`,
  `key`) and would stop on a new field, but it takes a new file as one
  more file of the app.
- `files` names `brand.webmanifest` too when the product has a name of
  its own (docs/brand.md): the bot writes it from `manifest.webmanifest`
  with the product's name, and the app points its manifest link at it.
  The files under `webui/` are the same on every install, so a relay's
  copy of the app still matches.
- `built_at` is the newest modification time of the files. So the hash
  changes when a file changes, not at each start.
- The manifest is not a file in the repository. The bot makes it.

**The key.** When a relay runs, the key is in the relay key file
(`sign_private` and `sign_public`, made on first use, under the rules of
that file), and `GET /api/relay/status` gives it as `sign_public`. A
relay-origin phone pins it. Without a relay, the bot signs with a key
that it makes for the process; the own origin needs no pinned key. The
helpers are `relay_crypto.signing_keypair`, `sign_manifest` and
`verify_manifest`.

**Where the bot serves it.** `GET <base>/manifest.sig.json`, without
auth (it is public data), with `Cache-Control: no-store`. `GET
/api/bundle` gives the same document to the owner: the relay client
forwards only `/api/` paths, so this is the route through the relay.
`/api/me` gives the bundle hash as `bundle`. Each file the manifest names
is at `<base>/<file>` and at `GET /api/app/<file>` (the route through the
relay), `headers.json` among them. Without the `cryptography`
package the bot signs nothing: `bundle` is "", both routes answer 404,
and the app on the own origin skips the check.

**The bot's own check.** The bot compares each static file that it
serves with the manifest, and all the files every 15 seconds. The
deployed tree is what the bot vouches for, so a file that changed on
disk (a deploy that did not restart the bot) makes it sign the files
again at once, on the check or on the first request for the changed
file, and the manifest a phone fetches next names the files it was
served. A served file that matches neither the manifest nor the disk
is logged once and stays unsigned: a phone refuses it.
`refresh_bundle()` signs on demand.

**The service worker** (`sw.js`, which runs `bundle.js`). It keeps the
trusted manifest in Cache Storage (`tacitus-webchat-v3-bundle`) beside
its copies of the files (`tacitus-webchat-v3`).

- `sw.js` is a loader, small and stable. The browser fetches it, and the
  `bundle.js` it imports, only from the page's origin: from the bot on
  the tailnet, from the relay on the relay's origin. So the worker's code
  is in `bundle.js` (`TacitusWorker`), a signed file of the app like the
  others. At each start (the browser stops an idle worker and starts it
  again for the next event) the loader reads the trusted manifest and the
  kept copy of `bundle.js` from Cache Storage, and runs that copy as text
  when its sha256 is the one the manifest names. Else (a first load, a
  refusal, a browser that does not run the text) it runs the copy that
  came with `sw.js`. It never fetches the code it runs. It registers the
  listeners itself and hands each event to `TacitusWorker.start({CACHE,
  STATE})`, whose functions (`install`, `activate`, `push`, `click`,
  `message`, `serve`) are the interface; `TacitusWorker.v` numbers it
  (1), and a copy of another number does not run. The rules for the
  app's own GET requests (not `/api/`, the relay's routes or the
  manifest) stay in `sw.js`.
- To run that text the worker's policy must allow it (`'unsafe-eval'`,
  in the worker alone; the page's policy does not). The bot sends
  `sw.js` with no policy; the relay sends it `relay_server.WORKER_CSP`.
  A relay that sends the page's policy with `sw.js` gets the copy that
  came with it, a release behind until the relay updates.
- So a release that changes `bundle.js` reaches the worker as any file
  does, through the relay too, and runs in it from its next start: a
  worker can run a release before the page does (the page runs it from
  its next start). The messages between the page and the worker stay
  compatible from one release to the next. A change to `sw.js` reaches a
  phone only from the page's origin: at the next start on the tailnet
  (the own origin), or once the relay serves that release (the relay's
  origin). It is rare; a release that makes one says so.
- Before it has a manifest (the first load), it serves as before and
  keeps each file. The own origin is trusted by definition. The first
  manifest that the page brings must match each file kept until then, or
  the app stops.
- With a manifest, it serves and keeps a file from the network only when
  the file's sha256 is the manifest's (a route of the app counts as
  `index.html`). For another file, the kept copy serves (the worker
  checked it when it kept it) and the worker marks the file as suspect.
  When there is no kept copy, the app stops.
- The kept copy also serves when the network fails, takes over four
  seconds, or answers a server error (`fetchOrCopy`): the proxy in front
  of the bot (`tailscale serve`) answers 502 while the bot restarts for
  an update. A 404 stays a 404. Without a kept copy the page gets the
  network's answer;
  an image that fails loads once more a moment later, and the logo hides
  while it fails, so the menu shows the name alone.
- On the own origin the page brings the manifest at each start
  (`adopt`). The worker replaces each kept copy that a new manifest does
  not name with the network's copy, which must match. After a suspect
  file it fetches each file again: a file of a new release matches, and
  a changed file stops the app. A copy that it cannot fetch stays. Off
  the tailnet, and always on the relay's origin, the worker fetches
  nothing, and the page brings a new release from the bot through the
  relay (next item).
- Through the relay, the page brings each new release from the bot
  (`bring` in `app.js`): the bot's own copy off the tailnet after
  start-up (`updateOverRelay`), the relay's copy at every start before
  the chat (`checkBundle`). The relay carries the files only as sealed
  frames, as it carries the chat:
  1. The page fetches the manifest (`GET /api/bundle`) and checks its
     signature (`verifyBundle`).
  2. The worker checks the manifest under the key of the manifest that
     it trusts. The bot's own copy needs a manifest checked on the
     tailnet (without one it does nothing); the relay's copy checks its
     kept files against its first manifest, which the page checked
     against the QR's hash. It answers the files whose kept copy the
     manifest does not name, a file it never kept among them.
  3. The page fetches each such file from the bot (`GET
     /api/app/<file>`) and compares its sha256 with the manifest.
  4. The page gives the files to the worker (`postMessage`). The worker
     checks the manifest and each sha256 again, keeps each file with the
     type the bot sent and the release's headers (below), and then
     trusts the new manifest.

  The worker keeps all the files or none, and its trusted manifest moves
  only to the bot's current one: on the relay's origin a release comes
  only from the bot, and a file from the relay is kept only when it is
  the signed one, so a relay a release behind (or ahead) neither stops
  the phone nor moves it back. A file that does
  not match, a manifest under another key, or a file that did not come
  keeps nothing; the bot's own copy notes the error for the bot (`POST
  /api/diag`), and the relay's copy says "This phone could not take the
  latest version of the app from Tacitus yet. Trying again." and runs no
  chat until it can. After an update the page shows "A new version of
  Tacitus is ready." above the composer with an Update button; an update
  on the tailnet shows the same note. The
  note stays until the owner taps Update, which reloads the page onto the
  kept release; the page never reloads by itself in a conversation (the
  website's copy reloads only at its start, before the chat opens).
- **When an open app looks for a release.** At start; when the bot signs
  the app again (a deploy that changed the app's files restarts nothing,
  so `refresh_bundle` appends a `release` event naming the new bundle);
  when the stream comes back after a restart and `/api/me` names another
  bundle; and when the app comes back to the screen, at most once a
  minute. A look that fails tries again at the next of these.
- **The release's headers.** Each copy the worker keeps carries the
  security headers that the manifest's `headers.json` names for its path
  (`KEEP_HEADERS`: the policy, `nosniff`, the referrer policy and
  `Cross-Origin-Resource-Policy`), whether it came from the network or
  from the bot through the relay, and a kept copy whose headers the block
  changes takes them: a release that changes only the page's policy
  reaches a phone off the tailnet, and shows the same line. The worker
  keeps the block with the trusted manifest. A manifest without
  `headers.json` (an earlier bot) keeps the headers of the copy each file
  replaces, and a file from the network its own.
- When the app stops, the worker deletes its copies and records the name
  of the file. It sends each page of the app to a refusal page that it
  writes itself, with no script and `default-src 'none'`. The page gives
  the product's name (the one each start of the signed app tells the
  worker after `/api/me`, `{product}`, kept beside the trusted manifest;
  "Tacitus" until one has), the name of the file and a "Check again"
  link (`./?recheck`). That link
  clears the refusal and the manifest: the next load is a first load
  again, and the next manifest checks it.
- A browser with no service worker (none yet, or blocked): the page
  fetches each file again and compares it.

**The page** (`app.js`, `checkBundle`). On the bot's own origin it checks
after start-up: it fetches `manifest.sig.json`, checks the signature
(`verifyBundle`) and gives the manifest to the worker. Off the tailnet,
the bot's own copy takes a new release through the relay after start-up
(above), and does not attest. The copy of the
app that the relay serves (on the relay's origin) checks before the chat
runs. It refuses a pairing link without the bundle hash (`b`), and stops
with "Code verification unavailable" before it makes a key when it has no
`verifyBundle` (docs/webchat-relay.md, Pairing). Then, at every start:

1. It fetches the manifest through the relay's sealed channel
   (`/api/bundle`).
2. The first time, it checks the manifest against the bundle hash that
   its pairing carried (`bundle` in the pairing record, from the QR
   code). After that, it checks it against the key that signed it
   (`signKey`, which it keeps with the pairing after the first check).
3. It gives the manifest to the worker with `pin`: the worker then takes
   a later manifest only when the same key signed it. The page brings
   each file the worker lacks from the bot (above): at the first check
   the files the relay's copy did not hold, after it each file of a new
   release.
4. When the worker holds each file of the manifest, the page sends
   `POST /api/relay/attest {"bundle": "<hash>"}` through the relay: the
   new hash after an update.

At the first check, a file of the relay's copy that the bot did not sign
shows the refusal ("<product> stopped", with the file), and the page
attests nothing. A check that cannot run (a browser without
Ed25519, a pairing record without the hash) stops the relay's copy too:
it runs no chat it has not checked.

`verifyBundle(doc, expectedHash, pinnedKey)` (`bundle.js`) checks the
shape (exactly `v`, `files`, `built_at` and `key`; `v` 1; an integer
`built_at`; plain paths; sha256 in hex), the Ed25519 signature under the
key that the manifest names, that key against `pinnedKey`, and the
bundle hash against `expectedHash` (each only when given). It returns
`{hash, key, files, builtAt}`, or throws a `BundleError`. It needs
Ed25519 in WebCrypto (Chrome 137, Safari 17 and Firefox 129, or later);
a browser without it gets a plain error, which the own origin ignores and
which stops the relay's copy.

**The attestation.** `POST /api/relay/attest` is the one route under
`/api/relay/` that the relay client forwards from a device at any level
but `"off"` (the relayed owner routes come only from an approved
own-origin phone). The web front end takes it only with `X-Tacitus-Relay` (else
400) and from the owner (the relay client's cookie). It compares the hash
with the hash that it signs now, and writes the result into the device's
record in the key file:

- the same hash: `bundle_verified: true`, `attested_bundle: "<hash>"`
  and `attested_release` (the bot's release then, from the code tree's
  `.version`, else its `.deployed-commit`); answer 200 `{"ok": true,
  "bundle_verified": true, "release": ...}`;
- another hash: `bundle_verified: false`; answer 409 `{"error": ...,
  "bundle_verified": false}`;
- an unknown device: 404.

The record is information for the owner: the list under "Add a device"
says "app not checked" beside a device whose check did not pass. It grants
nothing: the code that made the check came from the relay, so a
dishonest relay can post the same hash. An approved relay-origin device
reads and chats whether or not it attested, and gets
`X-Tacitus-Relay-Cards: allow` only when the owner allows it card buttons
("Allow card buttons on this phone", or "Allow Send and Create buttons
on this computer", beside it under "Add a device",
which sends `POST /api/relay/approve {"device", "cards": true}`, or
`webchat-relay.py approve --cards`; docs/webchat-relay.md).

**The bootstrap, and what the check does not cover.** The first load of
the relay's copy of the app runs before any check. It can only pair: the
chat waits for the check. The bundle hash in the pairing QR code (shown
in the owner's web chat) closes this window for an honest copy: a copy from
another release fails the check. It cannot close the window against a
relay that serves changed code on purpose from the first load. That code
can skip the check, and it can post the bundle hash, which is public. The
attestation is a claim that the code on the phone makes. Also, the
browser replaces the service worker when the server sends a new
`sw.js`, and the old worker cannot stop it: on the relay's origin the
loader is the relay's, and it decides which code the worker runs. So the
check protects against a copy from another release, a changed file in a
static folder, and mistakes. It does not make the code from a dishonest
server honest: that needs a check outside the page (a browser extension,
as Code Verify is), or the own origin.

Plainly: pairing through the relay trusts the relay's copy of the app at
pairing time and at each update of the service worker. After the first
check every release comes from the bot, sealed, on both origins: the
relay can hold an update back, but cannot change one. The owner chooses
for each relay-origin device whether it may press card buttons. Pairing
on the tailnet (the own origin) has no such trust: the relay never
serves code to that phone, and the phone checks each file of a release
it takes off the tailnet against the bot's signature.
