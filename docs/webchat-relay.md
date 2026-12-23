# Web chat relay

**Status:** wired (2026-10-31). The web front end starts the relay client
when its config contains a `relay` block. The web app then pairs and
communicates through the relay. No relay is deployed yet. Enabling it
requires only a config change (see Owner steps). This feature is part D
of the Tacitus web chat. Part A is the web front end
(`botcore/botcore/chat/web_frontend.py`). Part B is the web app
(`botcore/botcore/chat/webui/`). Part C is shadow mode
(`botcore/botcore/chat/shadow_frontend.py`).

| File | What it is |
|---|---|
| `relay/relay_server.py` | The relay: one standalone stdlib script, no repository imports |
| `botcore/botcore/chat/relay_client.py` | The bot side: `start_relay`, `RelayClient`, the key file, the owner CLI |
| `botcore/botcore/chat/relay_crypto.py` | The protocol with no I/O: pairing, handshake, sealed frames, the handoff code and its sealed blob |
| `botcore/botcore/chat/webui/app.js` | The app's relay transport: the same protocol in WebCrypto, the pairing, "Add a device", the handoff code on the hosted app |
| `botcore/botcore/chat/webui/qr.js` | The QR encoder for the pairing link (byte mode, level M, versions 1 to 40) |
| `botcore/botcore/chat/webui/bundle.js`, `sw.js` | The check of the app's code against the bot's signed manifest, and the service worker: `sw.js` is its loader, `bundle.js` its code (docs/webchat.md, Code integrity) |
| `botcore/botcore/chat/web_bundle.py` | The bot's side of that check: the manifest of `webui/`, signed at start |
| `botcore/botcore/chat/relay_qr.py` | The same encoder in Python, for the CLI's QR code on a terminal |
| `scripts/webchat-relay.py` | The owner CLI: `init`, `show`, `pair`, `handoff`, `approve`, `revoke`, `rotate` |
| `relay/install.sh`, `relay/snippets/` | The operator's install: a pinned commit, a confined unit, the nginx blocks |
| `tests/test_relay.py` | Crypto, relay rules, the web front end's routes, a loopback run of the whole path, each attack the security review found, rotation, and the handoff to a computer with each refusal of the relayed owner routes |
| `tests/test_web_bundle.py` | The signed manifest, its routes, the signing key in the key file, and the attestation |
| `tests/test_relay_install.py` | The install script's checks, the units it writes (the relay and its updater), the nginx rules |
| `hosted/` | What the hosted app's site repository holds: `deploy.yml` (its workflow), `build.py` (verify a signed release, build the site), `README.md`, `relays.json.example` (The hosted app) |
| `tests/test_hosted_site.py` | The site build: each verification refusal, the built tree, `release.txt`, the workflow's pins and permissions |
| `tests/fixtures/relay_vectors.json` | The protocol with fixed keys, made by `relay_crypto`; the app reproduces it in a browser (`tests/test_webui_relay.py`, and `tests/test_webui_handoff.py` for the handoff) |

## What it is for

The owner reaches the web chat over the tailnet, or on the bot's own machine
(`http://127.0.0.1:8470/chat/`) with no Tailscale at all. A phone off the tailnet
(on cellular, without Tailscale, or on a managed device that cannot run it) reaches
it through the relay. The relay is a small public service that Tacitus runs. The
relay must never be able to read a message. An install's mail content passes through
the relay only as ciphertext. The threat model (`docs/security-model.md`) treats the relay
operator as honest but curious at best and possibly compromised.

## The model

```
 phone (browser)              relay (public, TLS)            bot host (the owner's)
 web app + device key         routes by install id           RelayClient thread
                                                             (outbound only)
 seal a request  ── POST /r/I/c ──▶ queue the frame  ◀── POST /r/I/bot ── long-poll, 25 s
                                    hand it to the poll ──────────────▶ open it, replay it on
                                                                        http://127.0.0.1:8470/chat
 open the answer ◀── 200 + frame ── match it by id   ◀── POST /r/I/bot ── seal the answer
```

The bot makes an outbound connection, the same way Home Assistant Cloud
does. No port opens on the owner's network. The owner does not need a DNS
name or a certificate. The relay matches the phone and the bot by install
id. It then forwards frames that are sealed end to end between the two.
Home Assistant's remote UI passes the TLS connection through to the
instance. In this design, the relay terminates TLS. The end-to-end
encryption layer sits inside that TLS connection. Because of this, the
relay can run behind any ordinary TLS terminator.

The relay can see install ids, frame kinds, frame sizes (up to 256
bytes), timing, and random session and frame ids. It holds no key that
can open a frame.

## Where the app's code comes from

This part of the design decides what a compromised relay can do.
End-to-end encryption in a web page protects only against parties that
do not deliver the page's code. A relay that serves the app can serve a
changed app instead. A changed app reads everything the phone shows. No
cryptography inside the page changes that. So the phone gets its code in
one of two ways. The bot records which way at pairing time. A computer
added with "A computer" gets its code in a third way, from the hosted
app (The hosted app, below).

**Own origin (the default on the tailnet).** The owner pairs while the phone is
on the tailnet. The pairing link opens the app from the bot's own origin
(`public_url`, the tailnet address). B's service worker caches the static files
there. Off the tailnet, the cached app starts from the service worker. A fetch
that has not answered in four seconds gives way to the cached copy. The app
then calls the relay cross-origin. The relay answers CORS on `/c` and `/sse`
with no credentials. The client key header and the sealed frames are the only
authentication. The relay never serves code to this device. A new release
reaches the device off the tailnet from the bot. The page fetches the signed
manifest (`/api/bundle`) and each changed file (`/api/app/<file>`) in sealed
frames, the same way it fetches messages. The page and its service worker check
each file against the bot's signature before the worker keeps it
(docs/webchat.md, Code integrity). The worker's own code (`bundle.js`) and the
page's security policy (`headers.json`, which the bot signs) arrive the same
way. A compromised relay sees ciphertext and nothing else. It can hold an
update back, but it cannot change one.

**Relay origin ("Phone not on your network").** For a phone that never joins the tailnet, and
for an install with no Tailscale at all, a relay on a hostname of its own serves a copy of the
app (`--static`, which `relay/install.sh --with-app` sets). The owner chooses this option
under "Add a device", "Another phone" ("Phone not on your network"). The dialog offers this
option once the bot signs its app bundle. `webchat-relay.py pair --relay-origin` does the same
thing on a terminal. That pairing link opens the relay's copy (`a`, the relay URL as a folder)
and carries the bundle hash (`b`). The bundle hash is the sha256 hex of the canonical manifest
of `webui/` that the bot signs (`WebFrontend.bundle_hash()`; docs/webchat.md, Code integrity).
The QR code carries the hash from the owner's screen to the phone, past the relay. The bot
records the device as `origin: "relay"` with its `bundle`. `relay_origin_access` may stay
`"off"`: this pairing does not use it.

The relay's copy of the app is a bootstrap. It refuses a link without
`b`. When it has no `verifyBundle`, it stops with "Code verification
unavailable" before it makes a key. Once the device is approved, the page
fetches the bot's signed manifest through the sealed channel at every
start and before the chat runs. It checks the manifest against the bundle
hash from the QR code, then against the key that signed it. Its service
worker checks each file of the copy against the manifest. A file the copy
lacks comes from the bot, sealed. When each file matches, the phone posts
the bundle hash to `/api/relay/attest`. The bot records `bundle_verified`
and its release for the device. A mismatch at this first check shows
"<product> stopped" with the file that differs. The phone attests
nothing. After the first check, the phone takes each new release from the
bot through the sealed channel, the same way an own-origin phone does off
the tailnet. It attests the new hash. The relay keeps only a file that is
the signed one, so the relay's copy may be a release behind or ahead.
Only `sw.js`, the worker's loader, still comes from the relay (What the
check buys).

**What such a device may do.** Once approved, the device reads and chats (`"chat"`:
everything but the card actions), whether or not it attested. A conversation's Done
and Not done count as card actions, because either can answer a close card or close
an item. The device may still mark one as waiting. The record of its check grants
nothing. The list under "Add a device" shows it ("app not checked" beside a device
whose check did not pass). The device presses card buttons (Send, Create, Publish)
only when the owner allows them for that device. The owner uses the
"Allow card buttons on this phone" box beside it under "Add a device"
("Allow Send and Create buttons on this computer" for a computer; off by default;
Approve sends it, and on an approved phone it approves again), or `webchat-relay.py
approve --device
<id> --cards`. A device that waits for approval gets nothing.

**What the check buys.** At pairing, the check stops a copy of the app
that is not the bot's: a copy from another release (the relay and the bot
out of step, Running the relay), a changed file, or a stale copy. After
that, the phone runs the bot's releases, sealed. The check does not stop
a relay that serves changed code on purpose from the first load. That
code can skip the check and post the bundle hash anyway, because the
attestation is a claim that the phone's code makes, and the hash is
public. The browser installs a new service worker whenever the relay
sends one. The loader (`sw.js`) chooses which code the worker runs. So a
verified relay-origin device still runs code that a dishonest relay can
choose. That code reads what the phone shows and chats as the owner. The
check alone never lets it press a card button. The six-digit code and
Approve still keep the relay from pairing a phone of its own. The list
shows where each phone's code comes from, so the owner can remove a relay
copy at once.

Plainly: pairing through the relay trusts the relay's copy of the app at
pairing time and at each update of the service worker. The owner
chooses, for each such device, whether it may press card buttons.
Pairing on the tailnet (own origin) has no such trust. A check outside
the page (Later work) would close this.

A relay-origin pairing without a bundle hash is the older kind, from
before the signed bundle existed. The bot refuses it unless the
owner-private `chat.json` sets `relay_origin_access` (default `"off"`).
The current app also refuses a link to the relay's copy that holds no
hash. When such a device is let in, it gets the configured level:
`"read"` allows GET requests only (and the attestation), `"chat"` allows
everything except the card actions, and `"all"` lifts the limit
as the owner's explicit choice. Below `"all"`, the device presses card
buttons only when the owner allows them for it.

**Hosted copy ("A computer").** A computer that never joins the tailnet,
and is not the bot's machine, opens the app from a hosted copy at
`hosted_app` (`https://tacitus-ai.github.io/` by default; see "The
hosted app" below for where its code comes from and what its host is
trusted for). It pairs with a handoff code that a device already signed
in shows (see "Pairing, A computer with a code"), never with a link. The
pairing payload reaches it sealed, through the relay. The payload
carries the bundle hash (`b`), and the bot records the device as
`origin: "hosted"` with its `bundle`. The device is treated as a
relay-origin device paired with the hash. Once approved, it reads and
chats (`"chat"`), presses card buttons only when the owner allows them
(`cards_allowed`), and checks its code and attests as the relay's copy
does. The copy the host served may be a different release than the
bot's. After approval, the computer takes the bot's signed bundle
through the sealed channel and runs that. A hosted device without a
bundle hash is let in at no level.

The bot records `"own"` only when the link's app URL has the origin of
the web block's `public_url`, compared after normalization.
Normalization means: the scheme, the host lowercased and without a
trailing dot, and the port written out (`https://host:443` is
`https://host`). It records `"hosted"` when the app URL has
`hosted_app`'s origin. Such a pairing opens `hosted_app` itself and
carries the bundle hash. A `hosted_app` on `public_url`'s origin or the
relay's origin turns the handoff off. Any other app URL, the relay's
origin under any spelling, a URL with a backslash or user info, or a bot
with no `public_url`, makes a `"relay"` device. `new_pairing` refuses a
`"relay"` device unless asked for one. With a bundle hash, the app URL
must also have the relay's own origin (`on_relay_origin`).

The origin is a property of the device key, not a claim the phone makes.
The pairing secret travels in the fragment of a link that opens one
origin, or sealed under a handoff code to a page on the hosted origin.
Only a page on that origin reads the secret. The device's private key
then lives in that origin's storage. A relay-origin or hosted page
cannot read the storage of the own-origin app, because of the
same-origin policy.

### The hosted app

A computer that never joins the tailnet, such as a work laptop or a library
machine, runs the app from a site of its own: `https://tacitus-ai.github.io/`
by default (`hosted_app` in the `relay` block, Config). Pairing for this kind
of computer is described under Pairing, A computer with a code. What the
computer may do once it is approved is the hosted copy above.

**Where its code comes from.** The site is the GitHub Pages site of the
public repository `tacitus-ai/tacitus-ai.github.io`. It is built from
this repository's `hosted/` folder (Running the hosted app). Its
workflow (`hosted/deploy.yml`) runs every hour. It fetches the release
tags and `main` of `arpg/tacitus`. It verifies the newest `vX.Y.Z` tag
the way an install's updater does (docs/updates.md, "The trust root").
The verification checks four things: an annotated tag with its own name
inside, an SSH signature by a key in the Pages repository's pinned
`release-key.pub` with an ED25519 key, the commit in `main`'s history,
and no new key in the release's own key list. It then publishes that
release's `webui/` unchanged. It adds the Pages repository's
`relays.json` and a `release.txt` (tag, commit, and the hash of the
app's file list). It needs no secret. It reads a public repository and
deploys with the job's own Pages token.

**What it is trusted for.** The hosted copy is a bootstrap, like the
relay's. At pairing, it checks itself against the bot's signed manifest.
After that, it takes the bot's releases through the sealed channel. So
the site may serve another release than the bot runs. The site is
trusted at two moments, as the relay's copy is. The first moment is when
the computer is set up: the page that reads the code and opens the
sealed setup is the site's. The second moment is at each fetch of
`sw.js`, the worker's loader, which the browser takes only from the
page's origin. Whoever can push to the Pages repository, or change its
settings, chooses that code (What the hosted app's host can and cannot
do). So:

- Only the owner keeps write access to the Pages repository: no team, no
  bot account, no deploy key, no token with write access.
- A branch ruleset on its `main` blocks force pushes and deletions.
- No other repository of the `tacitus-ai` organization publishes Pages.
  GitHub serves each at `tacitus-ai.github.io/<name>/`, the same origin,
  where its pages could use a paired computer's key (the hosting rule
  under Running the relay).

A device that opens the chat on its bot's own address, such as the
tailnet or the bot's machine, never depends on this site.

## Pairing

1. In the web chat, the owner opens "Add a device" (Settings, then Devices, shown when the app
   reaches the bot directly and `/api/me` says `relay`): on the tailnet, or on the bot's own machine
   (a loopback page, signed in with the pairing token). It offers "This phone" (pair the browser in
   hand), "Another phone" (a QR code) and "A computer" (a computer with a code, below). On the bot's
   own origin (the page has `public_url`'s origin and is a secure context), "Another phone" opens an
   own-origin pairing at once (`POST /api/relay/pair` with `{}`) and offers
   "Phone not on your network" for a phone without Tailscale. On any other page (loopback, or a LAN
   address over plain http, where a phone has no WebCrypto), a phone could not pair on the page's
   origin. So the dialog makes no link until the owner taps "Phone not on your network"
   (`{"via": "relay"}`). It offers this option when `/api/relay/status` says `pair_relay` (the bot
   has a bundle hash). A's route calls `RelayClient.new_pairing()`. B draws the returned string as a
   QR code on a canvas (`qr.js`), with the link as text beside it, what the phone may do once
   approved, and the paired phones below. Without the UI, `scripts/webchat-relay.py pair` draws the
   same QR code on the terminal (`relay_qr.py`; `--print-link` prints the text; `--relay-origin`
   opens the relay's copy).
2. The string is a link, `<app url>#tr2=<base64url JSON>`. The JSON holds `v` (2), `r` (the relay
   URL), `i` (the install id), `k` (the bot's X25519 public key), `c` (the client key), `p` (the
   pairing id, 16 bytes as hex), `s` (the pairing secret, 32 bytes), `x` (the expiry, Unix seconds,
   ten minutes ahead), `a` (the app URL the link opens: `public_url`'s app, or `<relay url>/` for
   the relay's copy) and `b` (the bundle hash, 64 hex, when the bot has one). A link of version 1
   (`#tr1=`, `v` 1, neither `a` nor `b`) from an older bot still pairs on the bot's own origin. A
   browser never sends a fragment to a server, so opening the link does not put the secret in any
   log. The link is a bearer credential while it lasts: never send it through chat or mail.
3. The app reads the fragment and removes it from the address bar (`history.replaceState`, before
   anything else). It refuses a link whose `a` names another origin than the page's. On the bot's
   own origin it takes only `p`, `s` and `x` from the link. The relay URL, the install id, the bot's
   key and the client key come from `/api/relay/status`, which must answer (the phone is on the
   tailnet and signed in to the chat). A link that names another install or key is refused. A link
   whose relay is the page's own origin is one for the relay's copy of the app, where no bot
   answers. The app refuses it without `b`. It stops with "Code verification unavailable" when this
   copy has no `verifyBundle`, before it makes a key. It makes its own X25519 key pair (WebCrypto;
   the private half kept as PKCS#8 bytes, used as a non-extractable import of them). It keeps the
   key, with `b` on the relay's copy, in IndexedDB before it sends the pairing hello through the
   relay (so a lost welcome leaves a key the bot knows). It asks before it replaces an earlier
   pairing. A pairing that fails keeps the earlier one.
4. The bot checks the hello and records the device. The device id is the first 8 bytes of SHA-256 of
   its public key, as hex. The name is the one the phone gave, cleaned and cut to 40 characters. The
   bot also records the origin and the bundle hash the pairing carried. It spends the pairing and
   answers with a welcome. A relay-origin pairing without a bundle hash is refused while
   `relay_origin_access` is `"off"`, and stays unspent.
5. The new device waits for approval (`pending`, with its pairing code). The phone and the bot each
   derive the code from the hello's transcript hash `h` (after `c_p`): six digits of
   `SHA256("tacitus-relay/1 code" || 0x00 || h)` (the first four bytes, big-endian, modulo 10^6).
   The phone shows "This phone waits for approval ... code 123 456". The bot posts a notice in the
   owner's DM with the device's name and code. "Add a device" lists the device with its code and an
   Approve button. A relay-origin device also shows the "Allow card buttons on this phone" box,
   off by default (`webchat-relay.py show` and `approve [--cards]` without the UI). The owner
   approves only when the two codes match. Until then the device reaches nothing: every request is a
   sealed 403 (`{"pending": true}`) and an `open` ends with 403. Someone else who spent the link
   first shows another code, or the owner's phone fails to pair: the owner removes that device
   instead.
6. On the relay's copy, once approved, the app checks its code before it opens the event stream or
   reads a channel, at every start (Where the app's code comes from): the bot's signed manifest
   against `b`, each file against the manifest, then the attestation. A mismatch stops the app on
   "Tacitus stopped" and names the file. A check that cannot run stops it with "Code verification
   unavailable". The list under "Add a device", and `show`, give each device's origin, whether a
   relay or hosted copy's check passed ("app not checked" when it did not) and its card choice
   (`cards_allowed`).

A pairing works once and expires after ten minutes. At most eight
pairings can be open at a time. When a pairing expires, its secret is
removed from the key file at the next write. If a phone loses its
welcome message, it sends a plain hello. The phone's key is already
registered and waits for approval like any new key.

### A computer with a code (the handoff)

A computer that is not on the tailnet cannot scan a QR code with a
camera. It also cannot open the bot's page. A device that is already
signed in vouches for it instead. This device can be the owner's web chat
on the tailnet, the owner's web chat on the bot's machine, or an approved
own-origin phone connected through the relay. The vouching device never
copies its own key.

1. On that device the owner opens "Add a device" (Settings, then Devices), then "A computer"
   (`POST /api/relay/handoff`, or `webchat-relay.py handoff` on a
   terminal). The bot makes an ordinary one-time pairing (ten minutes,
   one of the eight open) on the hosted copy: `origin` `"hosted"`, the
   bundle hash, `handoff: true` and `by`, the device that asked (its id,
   or `"owner"` in the owner's own web chat). A phone through the relay
   holds at most two such codes open and makes at most ten a day (429
   past either, in plain words); the owner's own web chat has no limit.
2. The code: ten symbols of Crockford base32
   (`0123456789ABCDEFGHJKMNPQRSTVWXYZ`), 50 bits from the CSPRNG, shown
   as `ABCDE-FGHJK`. What a person types is read uppercase, with spaces
   and dashes dropped, `O` as `0` and `I` and `L` as `1`; any other
   character outside the alphabet, or a length other than ten, is not a
   code.
3. The KDF: `k = PBKDF2-HMAC-SHA256(password = the ten normalized ASCII
   symbols, salt = "tacitus-handoff/1", 600000 iterations, 32 bytes)`,
   one block. The mailbox at a relay is the hex of the first 16 bytes of
   `HMAC-SHA256(k, "tacitus-handoff/1 mailbox" || 0x00 || the relay URL
   without a trailing slash)` (32 lowercase hex); the key is
   `HMAC-SHA256(k, "tacitus-handoff/1 key")`. Both come from the one slow
   block, so the relay, which sees its mailbox, pays the whole KDF for
   each guess, and each relay sees a mailbox of its own.
4. The blob: `AES-256-GCM(key, nonce = 12 random bytes, the version-2
   pairing payload's JSON (the `#tr2=` JSON, with `a` = `hosted_app` and
   `b` = the bundle hash), aad = "tacitus-handoff/1" || the mailbox in
   ASCII)`, on the wire as base64url of `nonce || ciphertext`, at most
   4 KiB. The bot leaves it at its relay (`POST /r/<install>/handoff`),
   in the mailbox for that relay's URL, for the pairing's time left, and
   answers the code, the pairing id (`pairing`) and the address to
   open: `hosted_app`, with `?relay=<the relay URL>` unless the hosted
   copy's `relays.json` lists this relay (read once per ten minutes).
   A relay that does not take it drops the pairing again (503).
5. On the computer the owner opens that address, types the code, and the
   app derives `k` once and, for each relay in turn (`?relay=`, else
   `relays.json` in order), that relay's mailbox: it takes the blob once
   (`GET <relay>/h/<mailbox>`) and goes on to the next relay when there
   is none, it does not open, or the relay has not answered in eight
   seconds. It checks that `a` is its own page's
   address, and pairs as from a link (no fragment ever holds the
   secret). A wrong code finds no mailbox, or a blob that does not open.
6. The computer waits with its six-digit code like any new device; its
   device row carries the code's `pairing`, so the device that showed the
   code offers Approve for that computer alone. The owner approves it
   under "Add a device" on the tailnet, or on the phone that started the
   handoff (the relayed owner routes, What the bot forwards): that phone
   approves, and removes, only a computer its own handoff set up. A handoff started through the relay and an approval made through
   it each post a notice in the owner's DM naming the phone, and for an
   approval the computer's name and six-digit code. No notice, log line
   or record holds the handoff code.

The shared vectors in `tests/fixtures/relay_vectors.json` under the
`handoff` key provide the following data: a code, its relay, `k`, its
mailbox and key, the nonce, the payload, and the blob at 1000 iterations.
They also include the mailbox at a second relay, which is written with a
trailing slash. The same data at 600000 iterations appears under the
`production` key. The file also contains the normalization cases.

## Handshake and sessions

The handshake uses the Noise IK pattern. The phone knows the bot's static
public key in advance, from the QR code. It uses X25519 for key agreement,
HKDF-SHA256 for key derivation, and AES-256-GCM for encryption. It is not
wire-compatible with standard Noise. A fixed transcript hash and three HKDF
calls are easier to implement twice (Python here, WebCrypto in B) than a
full Noise state machine, and they need no library. `S` is a static public
key. `s` is its private key. `E`/`e` is an ephemeral key pair. `psk` is the
pairing secret (empty bytes on a plain hello).

The phone's hello:

```
header = 0x01 || mode (0 plain, 1 pairing) || pairing id (16 bytes, mode 1 only)
h   = SHA256("tacitus-relay/1" || 0x00 || install id || 0x00 || S_bot || header || E_phone)
es  = X25519(e_phone, S_bot)
c_s = AESGCM(HKDF(es || psk, salt=h, info="tacitus-relay/1 static"), nonce=0, S_phone, aad=h)
h   = SHA256(h || c_s)
ss  = X25519(s_phone, S_bot)
c_p = AESGCM(HKDF(es || ss || psk, salt=h, info="tacitus-relay/1 hello"), nonce=0,
             pad({"t": unix time, "name": ...}), aad=h)
h   = SHA256(h || c_p)
hello.c = header || E_phone || c_s || c_p
```

The bot recomputes each step. Opening `c_s` gives the phone's static key.
Opening `c_p` proves the phone holds `s_phone` (and, when pairing, the
secret). The bot refuses a clock that is more than ten minutes off. It
also refuses an ephemeral key it saw in the last ten minutes. It refuses a
device that is neither registered nor spending an open pairing. Then:

```
ee   = X25519(e_bot, E_phone)
se   = X25519(e_bot, S_phone)
h    = SHA256(h || E_bot)
okm  = HKDF(es || ss || ee || se || psk, salt=h, info="tacitus-relay/1 session", 80 bytes)
k_c2b = okm[0:32]   k_b2c = okm[32:64]   sid = hex(okm[64:80])
welcome.c = E_bot || AESGCM(k_b2c, nonce=("b2c\0" || 0), pad(pack({"device", "t"})), aad)
```

The phone derives the same keys and opens the welcome. What each piece
provides:

| Property | From |
|---|---|
| The relay reads nothing | every key needs an X25519 private key the relay never holds |
| Only the bot answers | `es` needs the bot's private key; a welcome from anyone else does not open |
| Only a paired phone gets a session | `ss` in the hello, `se` in the keys |
| Only a phone that saw the QR can pair | the pairing secret is in every key of a pairing hello |
| Past sessions stay sealed if both static keys leak later | `ee`: both ephemeral keys are gone |
| A replayed hello does nothing | the clock check and the ephemeral key cache, which keeps each key for twice the allowed clock skew (a hello stamped ten minutes ahead passes the clock check for twenty) and refuses every hello while full rather than forget one; a replay that gets through after a bot restart yields a session no one holds keys for |
| The owner sees which device asks to pair | the pairing code from `h`, shown on the phone and beside the waiting device |

A hello is sealed under `es` and `ss` only. Both of these use the bot's
static key. If that key leaks later, past hellos can be opened (the
device's public key, its name, the clock). Their sessions cannot be
opened, since those use `ee` as well.

A session lives in the bot's memory until it is idle for twelve hours or
the bot restarts. The bot keeps at most 32 sessions, and at most 4 per
device. The phone sends hello again when it receives an `err` of
`session` (and when the counter nears 2^48).

### Frames

Every frame on the wire is one JSON object:

```json
{"id": "<frame id>", "k": "<kind>", "sid": "<session id>", "n": 7, "c": "<base64url>"}
```

A sealed frame's nonce is a 4-byte direction tag (`c2b\0` or `b2c\0`) and
the 8-byte counter `n`. Its authenticated data is
`"tacitus-relay/1|" sid "|" kind "|" id`, so the relay cannot move a body
to another request, another kind, or another session. Each direction
keeps a replay window of 4096 counters, because concurrent requests may
arrive in any order. A frame that fails to open does not spend its
counter.

A sealed plaintext is `pack(head, body)`. It contains a 4-byte length, a
JSON object, then the raw body bytes. The body bytes are empty for every
kind except `req` and `res`. This means a file crosses base64 once, in
the frame. Sealing pads the plaintext. It adds a 4-byte length, the data,
and zeros up to a multiple of 256 bytes.

| Kind | From | Sealed | Plaintext |
|---|---|---|---|
| `hello` | phone | handshake | above |
| `welcome` | bot | yes | `{"device", "t"}` |
| `req` | phone | yes | `{"m": "GET", "POST", "PATCH" or "DELETE", "p": "/api/...", "h": {headers}}` and the request body |
| `res` | bot | yes | `{"s": status, "h": {"content-type", "content-disposition"}}` and the response body; a ping's answer is `{"pong": t}` |
| `open` | phone | yes | `{"since": seq}` (optional): open the event stream |
| `sse` | bot | yes | one event, `{"id", "event", "data"}`; the first carries the local stream's `{"retry", "data": ""}` |
| `end` | bot | yes | `{"s": status}`: the local event stream ended |
| `ping` | phone | yes | `{}`: is the session alive |
| `err` | bot or relay | no | `{"e": code}` only: `session` (say hello again), `auth` (pair again, or a removed device's stream ends), `replay`, `bad`, `busy`, `offline`, `timeout` |
| `close` | relay | no | none: the phone's event stream went away |

Frame ids are 1 to 64 characters of `[A-Za-z0-9_-]`. The phone uses 16
random bytes as hex. The relay keeps only these fields of a frame. It
checks each field. It replaces an `err` code it does not know with
`bad`. The relay carries nothing else in the clear.

## Transport

Plain HTTP carries all traffic. The bot uses long-poll: one request per
phone frame. The phone receives a chunked event stream. The bot side uses
only the standard library (`urllib`). The relay also uses only the
standard library (`http.server`). Only the bot and the phone need
cryptography.

| Route | Who | Request | Answer |
|---|---|---|---|
| `POST /r/{install}/bot` | bot | `Authorization: Bearer <relay token>`; `{"frames": [...], "wait": s}` (at most 64 frames, wait at most 25 s), and `"fresh": true` until the first poll of a bot that starts goes through | `{"frames": [...]}`: the phone's frames, after at most `wait` seconds; 401 no token, 403 wrong token or not activated |
| `POST /r/{install}/c` | phone | `X-Relay-Key: <client key>`; one `hello`, `req` or `ping` frame | the bot's `welcome`, `res` or `err` frame; 504 with `err` `timeout` after 30 s; 503 `{"error": "unavailable"}` for a bot offline and for a wrong key alike; 413 for a `hello` or `ping` over 4 KiB; 429 over the limits |
| `POST /r/{install}/sse` | phone | `X-Relay-Key`; one `open` frame (at most 4 KiB) | `{"ticket": <32 hex>, "ttl": 30}`: the stream's ticket, good once, for 30 s; errors as `/c` |
| `GET /r/{install}/sse?t=<ticket>` | phone | the ticket | `text/event-stream`, chunked: `data: <frame JSON>` per frame, `: ping` every 20 s, closed after `end` or `err`; 503 `unavailable` for an unknown, used or late ticket. The `open` frame reaches the bot when the ticket is spent |
| `POST /r/{install}/handoff` | bot | `Authorization` as for `/bot`; `{"m": <32 hex>, "c": <base64url blob>, "ttl": 1..600}` | `{"ok": true}`: the blob is held for `ttl` seconds, a same-`m` entry of this install replaced; 400 bad body, 401 no token, 403 wrong token or not activated, 409 a mailbox another install holds, 413 a blob over 4 KiB, 429 past 8 held for the install (or, for an install with no poll open, past its address's new-route meter), 503 the relay full. No CORS |
| `GET /h/{mailbox}` | computer | | `{"c": <blob>}`, and the blob is gone (one read); 404 `{"error": "not found"}` for one unknown or past its time; 429 past 20 lookups a minute from one address, found or not. CORS: any origin, no credentials, `GET, OPTIONS` |
| `GET /healthz` | operator | | `{"ok", "installs", "streams", "queued_bytes", "handoffs"}` to a monitor on the relay host (a loopback peer, no `X-Forwarded-For`); `{"ok": true}` to anyone else |
| `GET /...` | phone | | the static app from `--static` (on a hostname of its own only), with a strict CSP, COOP and CORP |

The relay checks a bot's token and a phone's key from the request
headers before it reads the body. A request from an unknown party never
causes the relay to read or parse a body. The relay returns its own
errors, such as a bad request line or an unknown method, as JSON that
includes the status phrase. A HEAD request returns a 405 with no body.

The install id in the URL path is 26 base32 characters of
SHA-256("tacitus-relay install\0" || relay token). The relay checks a
bot's token against the path using that hash, so it needs no table of
installs. The client key is HMAC-SHA256(relay token, "tacitus-relay
client"). The relay derives the client key from the token the bot polls
with. The relay checks a phone's `X-Relay-Key` from the headers before it
reads the body. A request without the key never causes the relay to read
or parse a body, and it does not use any of the install's limits. A wrong
key and an offline install receive the same response. A stranger who
knows an install id cannot tell whether its bot is online.

The bot keeps one long-poll request open at all times. It posts each
answer immediately on its own request with `wait` set to 0. The bot also
handles any frames the relay returns on those requests. On a failure, the
bot backs off starting from 1 s, doubling up to 60 s, with jitter. A 401
or 403 response causes the bot to wait at least 60 s.

When a bot starts, such as after a deploy restart, it does not feed any of
the event streams the relay holds open. The previous process ended without
notifying the relay. So the bot's polls include `"fresh": true` until one
goes through, and again after a `rotate`. The relay ends each stream whose
`open` frame a previous bot had taken, returning `err` `session`. The
phone then says hello again and opens a new stream. A stream whose `open`
is still in the queue belongs to the new bot and stays. Such a stream
otherwise stays open on the relay's keepalives with no events behind it,
while the app reads "Connected". A relay from before this change takes no
notice of the key.

`EventSource` cannot send a body or set a header. A query string would
appear in the TLS terminator's access log. So the phone posts the `open`
frame with its key in the header and receives a ticket. The stream's URL
carries only that ticket. A ticket works once and is valid for 30
seconds. The app reads the stream with a `fetch` and a streamed body. An
`EventSource` on the ticket URL also works. Once a ticket is used, the
URL opens nothing. The app reconnects itself with a fresh `open` frame
and sets `since` to the last event id it saw. The relay answers the
stream before the bot has opened its own stream. The app counts the
stream as open at the bot's first frame. The bot forwards the local
stream's opening `retry:` block. The web front end writes this block
once it holds its subscription. No event falls between the two.

Long-polling suits chat volume, which is a few frames a minute, and
passes every proxy. Each `urllib` request opens a new connection.
Keeping one connection alive with `http.client` is a later
optimisation.

## What the bot forwards

- The bot forwards only requests whose path starts with `/api/...` under the web front end's base
  path. The method must be `GET`, `POST` or `PATCH` (for example, a room's new name). The path must
  contain no `.` or `..` segment, whether raw or percent-encoded. The bot never forwards
  `/api/pair...` or `/api/relay/...` paths. It compares these blocked paths after decoding and
  lowercasing. The local server decodes each path segment before it routes, so `/api/%72elay/pair`
  is also refused. Pairing the web chat and managing relay devices happen in the owner's
  own web chat (the tailnet, or the bot's machine). One exception is `/api/relay/attest`, in exactly
  that spelling. A phone's check of its app (docs/webchat.md, Code integrity) posts to this route. A
  device at any level but `"off"` may post to it. The other exception is the relayed owner routes,
  described below. Nothing else under `/api/relay/` passes. The web front end refuses those routes
  again for any request that carries `X-Tacitus-Relay`, except for the two exceptions.
- **The relayed owner routes.** An approved device paired on the bot's own origin (its code never
  came from the relay or a host) may call four owner routes through the relay. Each route must use
  exactly this spelling and must have no query string: `POST /api/relay/handoff`,
  `GET /api/relay/devices`, `POST /api/relay/approve` and `POST /api/relay/revoke`. The client
  forwards these alone and marks each with `X-Tacitus-Relay-Device:
  <device id>`, which it sets from the session, never from the phone: a
  copy the phone sends is dropped with every header outside the short
  list below. The web front end takes such a request only when the mark
  equals `X-Tacitus-Relay` and the key file's record of that device is
  own-origin and approved; it then approves or revokes only a device
  whose pairing was a handoff that this same device started (`by`).
  Removing any other device, the phone itself among them, stays in the
  owner's own web chat, so a stolen phone cannot lock the owner's other
  devices out. A waiting device gets its pending 403, and a
  relay-origin or hosted device gets 403 on all four, whatever its card
  buttons. `/api/pair`, `/api/relay/pair` and `/api/relay/status` stay
  closed to every relayed request. `/api/me` says what applies
  (`owner_routes`: `"all"` in the owner's own web chat, `"handoff"` for
  such a phone, `"none"` for any other device).
  Never `/api/events` as a request: the event stream opens with an
  `open` frame, and an answer that turns out to be an event stream is
  cut. A replayed request gives up after 60 seconds in all.
- From the phone's headers only `content-type`, `accept` and
  `last-event-id`, printable ASCII. The bot adds the rest itself: the owner's credential,
  which is the `ea_web` cookie from `pair_token_file` and nothing else
  (A takes `Tailscale-User-Login` only on a connection from tailscaled,
  and refuses it from any other loopback client, so the relay client
  never sends it; without a readable token file every relayed request is
  a 401); `Host`, the loopback base URL's host and port, which A requires
  of an `/api` request (else 421); on a POST or a PATCH, `Origin`, the loopback base
  URL's origin (`http://127.0.0.1:<port>`), which A takes from a loopback
  client without the identity header; `X-Tacitus-Relay: <device id>`, so
  A can tell a relayed request; and `X-Tacitus-Relay-Cards: allow` or
  `deny`, whether this request may confirm a card (A's card action route
  answers 403 on `deny`). It sends no `Sec-Fetch-Site`, which A refuses
  as `cross-site` or `same-site`, and the phone cannot add one.
- Back to the phone only `content-type` and `content-disposition`.
- Bodies up to 10 MiB each way (the chat's file cap), about 13.4 MiB as
  a frame.
- The local URL must be `http` on loopback; the relay URL must be `https`
  (plain `http` only on loopback, for tests).
- A device paired through the relay's origin or on the hosted copy with
  a bundle hash reads and chats once approved, attested or not; one
  paired on the relay's origin without a hash gets `relay_origin_access`
  (above; nothing at `"off"`, the default), and a hosted one without a
  hash gets nothing. Either presses card buttons only when the owner approved it
  with them (`cards`), or, without a hash, at `"all"`. One paired through
  the bot's own origin gets everything; one waiting for approval gets
  nothing.
- Neither the relay nor the loopback server can redirect the bot: a 3xx
  is an error, never followed with the relay token or the owner's cookie.

## What the relay stores and logs

The relay keeps all state in memory. There are no accounts. Nothing is written to disk.
For each online install, the relay stores the client key (derived from the token), the
last poll time, the queue of phone frames for the bot, the requests waiting for an
answer (indexed by frame id), the open event streams, the stream tickets not yet spent,
a rate bucket, and whether a phone has used that bucket. A route expires 60 s after the
bot's last poll. For each source address, the relay keeps a bucket that meters new
routes and a bucket that meters mailbox lookups. The source address itself is never
logged. The relay also stores handoff blobs by mailbox. Each blob records its install,
its time, and the source address (an IPv6 /48) that left it. The /48 prefix caps the
number of blobs per address. A blob is held until it is read once or until its time
passes, which is at most ten minutes. A blob is kept when a bot stops polling. A
restart drops every route. Bots reconnect within seconds, and phones say hello again.
After a `rotate` (Rotation, below), the bot polls under a new install id. The old route
expires 60 s after the last poll under it.

The optional `--allow-file` lists the install ids the relay serves.
This is the hosted tier's activation list. The file is reloaded when it
changes.

What the relay logs (stderr, to the journal under the unit): one line at
start (`relay: listening on <bind>:<port> static=<dir or -> allow=<file
or ->`, and a second line when it serves the app), then one line per
request, with no frame content, no query string, no header and no
address:

```
2026-10-30T22:00:00Z POST c t7iapcqjg3nnr2a3nj6p3dmafl 200 in=812 out=1103 41ms
```

A mailbox lookup logs `GET h - 404 in=0 out=24 0ms`. No log line
names a mailbox. A deposit's log line names the install, the same
way a poll's log line does.

The nginx block in front of the relay keeps no access log for
`/relay/`. It logs its rate refusals at `info`. As a result, neither an
install id with a client address nor a stream's ticket lands in the
host's logs.

The bot logs the following about the relay: `relay: connected`, a
failure once per kind (an HTTP error is logged as its status code
only, never the relay's text),
`relay: paired device <id> (<name>); it waits for approval`, and
"hello refused" at most once a minute with a count. The same status
code, never the relay's words, is stored as `last_error` in
`/api/relay/status`.
## Limits

Every limit applies per install unless stated otherwise. The
`relay_server.Limits` structure holds these limits.

| Limit | Default |
|---|---|
| Frame size | 16 MiB |
| Phone frames queued for the bot | 64, and 32 MiB |
| Phone requests waiting for an answer | 32 |
| Open event streams | 8 (a ninth closes the oldest); one per session: a stream whose `open` names the session of an open one replaces it, since a page holds one stream and has let the old one go |
| Concurrent bot polls | 4 |
| Phone frames per second | 20, burst 100 |
| A `hello`, `ping` or `open` frame | 4 KiB |
| Stream tickets not yet spent | 8, each good for 30 s |
| New installs per source address (an IPv6 /48 counts as one) | 20, then one per 10 s |
| Handoff blobs held | 8, each at most 4 KiB, for at most 600 s; 32 per source address (an IPv6 /48); 4096 in all (global). A full table makes room only for a bot that polls, by dropping the oldest blob of an install no bot polls for; a deposit from such an install then gets 503, and a polling bot's blob is never dropped |
| Mailbox lookups per source address | 20, then one per 3 s (20 a minute) |
| Online installs (global) | 1000; a full table drops the idle route (no poll open) that no phone used, else the one idle longest |
| Queued bytes (global) | 512 MiB |
| Connections (global) | 2048 |

A stranger who learns an install id cannot spend these limits. Without
the client key, the relay refuses every frame first, from the headers.
Any token belongs to some install, so without an allow file anyone can
open routes. The meter per source address slows that down. A full table
makes room instead of refusing the next bot. The source address is the
peer's address, or, from a loopback peer (the TLS terminator on the same
host), the last `X-Forwarded-For` entry. The TLS terminator in front
handles slow-header clients. The relay's own socket timeout is 30 s. The
nginx block adds a limit per client address (20 requests a second, a
burst of 100, 32 connections). It allows 16 MiB bodies on `/bot` and `/c`
only (8 KiB elsewhere). It refuses a bot poll or a handoff deposit
without `Authorization`, and a phone POST without `X-Relay-Key`, before
the relay sees the request. On `/relay/h/<mailbox>` it accepts GET only
and adds a meter of 20 requests a minute per address (the
`tacitus_relay_handoff` zone in `nginx-http.conf`).

The bot bounds what a relay hands it, because a compromised relay can
hand it anything. The bot accepts at most 64 frames from one answer (48
MiB at most). The bot accepts at most 64 frames waiting for its eight
workers and drops the rest. The bot does not read an error body. The bot
pauses for a second after an empty answer that came early. The bot keeps
one event stream per frame id and eight in all. When the oldest stream
gives way, its phone hears `err` `busy` and opens a new stream instead of
holding a stream that nothing feeds. The bot allows four sessions per
device. The web front end's event stream notices a client that left
within a second, so streams opened and dropped fast do not hold its 64
connections.

## What a compromised relay can and cannot do

It **cannot**:

- read a request, an answer, an event, a file, a device name, or the clock in a hello;
- change a frame, move a sealed body to another request, kind, or session, or replay one
  (the counter window and the hello cache refuse it);
- answer as the bot (it has no bot private key);
- pair a device of its own: the pairing secret travels only in a link's fragment, and
  every new device waits for the owner's approval by its code. The exception is a link
  that opens the relay's own origin, where changed code could read the secret. This
  requires the owner's choice ("Phone not on your network", or `pair --relay-origin`).
  Such a device still waits for approval;
- make the phone pair with another bot: on the bot's own origin the app takes the relay,
  install, and keys from the bot, not from the link;
- make the phone send a message or press a button twice: the app sends a POST once,
  whatever `err` comes back;
- make a phone open a stored file as a page: through the relay a file is a raster image or
  plain bytes to download;
- make a phone that holds a checked copy of the app run a file that the bot did not sign:
  its service worker serves the copy it checked in its place, or stops the app when it
  holds none. The phone takes new releases only from the bot, sealed (docs/webchat.md,
  Code integrity), until the relay sends a new service worker (below);
- learn which installs are online from the outside: `/healthz` gives its counts only on
  the relay host;
- reach the bot's loopback server: only an approved device's sealed request gets there,
  and the relay holds no device key (outside the relay-origin case below);
- press a card's buttons (Send, Create, Publish) through an own-origin device, or through
  a relay-origin device the owner did not allow them (`cards`), or confirm one by a typed
  code (the invariant in "For the web front end");
- read earlier sessions after a later key leak (forward secrecy);
- open a handoff blob, or learn its code: the mailbox it sees comes from the same slow KDF
  block as the key, so each guess at a 50-bit code costs it 600000 rounds of PBKDF2. A
  relay that asks the computer before or after the right one sees another mailbox. The
  blob lives ten minutes and goes at the first read. A blob it forges does not open under
  the code's key. A computer that pairs from a real one still waits for the owner's
  approval by its six-digit code;
- use a phone paired on the relay's origin, or a hosted computer, to pair or approve a
  device: neither reaches the owner routes. An own-origin phone reaches them only through
  its sealed session, and approves only a computer its own handoff set up.

It **can**:

- see which installs are online and when, and the addresses of the bots and
  phones that connect at the network level, though the relay process does not log
  them, and each frame's kind, size to 256 bytes, and timing;
- drop, delay or reorder frames, close streams, refuse service, and load the bot
  within the bounds above;
- forge an `err` frame, which is not sealed. The app reads one as a hint about
  the transport only. It says hello again, retries a GET once, or shows a note.
  For `auth`, the note says "Tacitus did not accept this device". For a POST, the
  note says the bot may have it anyway. The app never drops its keys over one;
- withhold or drop a handoff blob, or answer a lookup with 404. The computer then
  says the code did not work, and the owner makes a new one;
- keep the bot's relay token and the client key. They let it act as this
  install's bot at a relay, which it already is. `rotate` retires both with the
  install id (Rotation), so a token the relay kept names an install that no bot
  uses;
- on a phone paired through the relay's origin (only when the owner chose it),
  serve changed code when the phone loads the app, or send a new service worker,
  which the browser installs. Code that skips the check against the bundle hash
  and posts the attestation anyway reads everything that phone shows and chats
  as the owner, and presses card buttons on a device the owner allowed them. At
  pairing, a copy of another release, or one changed where the honest check
  looks, stops instead. After it, an honest worker serves only the bot's releases
  (Where the app's code comes from). A phone paired through the own origin is out
  of its reach, as long as nothing else is served on the relay's origin with it
  (the hosting rule under Running the relay).

## What the hosted app's host can and cannot do

The host is whoever can publish on the hosted app's origin. This
includes the owner of the Pages repository, anyone else with write
access to it, and GitHub.

It **cannot**:

- read a frame: the computer and the bot seal frames end to end, and
  the relay only carries them;
- pair a device while no one sets up a computer through it: the setup
  waits at the relay, sealed under a key derived from the ten-symbol
  code. The code reaches the site only as typed into its page. Every
  new device waits for the owner's approval by its six-digit code;
- change a release that a checked computer takes from the bot: those
  files come sealed and are checked against the bot's signature;
- reach a phone or computer whose code comes from the bot's own origin
  or from a relay: storage is per origin;
- press card buttons on a computer the owner did not allow them.

It **can**:

- serve changed code when a computer is set up, or a new `sw.js` at any
  later visit, which the browser installs: that code can skip the check,
  read everything that computer shows, chat as the owner, and press card
  buttons on a computer the owner allowed them;
- at setup, pass the typed code to a device of its own, and show that
  device's six-digit code on the computer, so the owner approves it;
- stop serving, or serve an old release (a computer that is already set
  up keeps running the bot's releases through the sealed channel).

In short: a computer added through the hosted app is as safe as
the access list of the Pages repository. Keep the access list to
the owner alone.

## Config

The `relay` block sits inside the `web` block of the chat config
file (`~/.ea-private/chat.json` for the bot):

```json
"web": {
  "public_url": "https://<host>.ts.net/chat",
  "pair_token_file": "<private_dir>/webchat-pair.token",
  "relay": {
    "url": "https://relay.example.net",
    "key_file": "<private_dir>/webchat-relay.json",
    "install_id": "t7iapcqjg3nnr2a3nj6p3dmafl",
    "app_url": "https://<host>.ts.net/chat/",
    "relay_origin_access": "off",
    "hosted_app": "https://tacitus-ai.github.io/",
    "wait": 25,
    "enabled": true
  }
}
```

| Key | Meaning |
|---|---|
| `url` | The relay's base URL. Required. `https`. |
| `key_file` | The key file, owner-private, mode 0600. Default: `webchat-relay.json` beside the web chat's store (the owner-private directory). Created on the first start when missing and `install_id` is not set. The relay stays off when the file is not a regular file of the bot's uid with mode 0600, when its directory is writable by another user, or when it is inside the resident's tree. |
| `install_id` | Optional pin: the bot refuses to start the relay when the key file is another install's, or missing. After a `rotate`, set it to the new id. |
| `app_url` | Where an own-origin pairing link opens the app. Default: the web block's `public_url`. A device is own-origin only when this is `public_url`'s origin. Without `public_url` (no tailnet) "Add a device" pairs a phone only through the relay (an own-origin pairing is a 409). |
| `relay_origin_access` | What a relay-origin device paired without a bundle hash (from before the signed bundle) may do: `"off"` (nothing; the default), `"read"` (GET only), `"chat"` (all but card actions), `"all"`. A phone paired with "Phone not on your network" (with the bundle hash) needs none of it: once approved it reads and chats. Either presses card buttons only when the owner approved it with them (`cards`), or, without a hash, at `"all"`. |
| `hosted_app` | Where a computer opens the app to take a handoff code (Pairing, A computer with a code). Default `"https://tacitus-ai.github.io/"`; `""` turns the handoff off. An https origin with the path `/` and nothing else; another value, or one on `public_url`'s or the relay's origin, turns the handoff off with a log line and leaves the relay running. |
| `wait` | The long-poll's wait in seconds (default 25, at most 55; the relay caps it at 25). |
| `enabled` | `false` keeps the block but leaves the relay off. |

The key file is in JSON format with mode 0600. It is rewritten through a
temporary file and a rename, under an flock on `<key file>.lock`:

```json
{"v": 1, "bot_private": "<base64url, 32 bytes>", "relay_token": "<base64url, 32 bytes>",
 "relay_url": "https://relay.example.net",
 "sign_private": "<base64url, 32 bytes>", "sign_public": "<base64url, 32 bytes>",
 "devices": [{"id": "b15625d7ae6abe8d", "public": "<base64url>", "name": "phone",
              "paired_at": 1793421333, "origin": "own"},
             {"id": "4f0c2a9e81d3b7c6", "public": "<base64url>", "name": "tablet",
              "paired_at": 1793421400, "origin": "relay", "bundle": "<64 hex>",
              "bundle_verified": true}],
 "pairings": [{"id": "<32 hex>", "psk": "<base64url>", "expires": 1793421933,
               "origin": "relay", "bundle": "<64 hex>"},
              {"id": "<32 hex>", "psk": "<base64url>", "expires": 1793421990,
               "origin": "hosted", "bundle": "<64 hex>", "handoff": true,
               "by": "b15625d7ae6abe8d"}]}
```

A pairing created behind a handoff code has `"handoff": true` and
`"by"` (the device that asked for the code, or `"owner"`). The device
that spends the code also has `"handoff": true` and `"by"`, plus
`"origin": "hosted"`.

A device record waiting for approval also has `"pending": true` and its
`"code"`. Approve removes both fields and writes `"cards_allowed"` (whether
a relay-origin device may press card buttons; only the owner sets it). A
relay-origin pairing, and the device that spends it, keep the `bundle` hash
the link carried. `sign_private` and `sign_public` are the Ed25519 key pair
that signs the web app (docs/webchat.md, Code integrity), created on first
use. A device that attested its app also has `"bundle_verified"`,
`"attested_at"`, and, while verified, the `"attested_bundle"` hash and the
bot's `"attested_release"`. None of these fields grants anything. The bot
refuses a key file that group or others can read, that another uid owns, or
that is a symlink. The key file and the `relay` block belong to the owner.
The resident (`ea-bot`) can read neither, so it cannot pair a device, read a
session, or move the bot to another relay. `ea_config.get_chat` keeps a
`relay` block only from the owner-private `chat.json`. A `relay` block in
`ea-config.json`, which the resident can write, is dropped.

## Rotation

`webchat-relay.py rotate --key-file <key file> --devices keep|drop` gives
the key file a new relay token. The install id is a hash of the token.
The client key is an HMAC under the token (Transport). So both the
install id and the client key change with the token. The bot's static key
does not come from the token.

- The client key in every pairing link shown so far reaches nothing,
  including the copy that a removed device kept. The relay answers a
  phone that shows this key `unavailable`, the same as it answers for an
  install that is offline.
- The relay knows the install by the new id. A hosted relay serves the
  install only when its allow file names it (Operator steps, 6). Give the
  operator the new id, and ask that the old one be removed. A relay
  without an allow file needs nothing. A `relay` block that pins
  `install_id` must name the new id. With the old id, the next start
  leaves the relay off.
- `--devices keep` keeps the bot's static key and the device records,
  whether approved or waiting. `--devices drop` makes a new static key as
  well and removes every device. The removed devices' push subscriptions
  go at the next push. There is no default. Both modes drop the open
  pairings, because their links name the old install.
- The command copies the old file first to `<key file>.<UTC time>.bak`
  beside it, with mode 0600. It never overwrites another backup. The new
  file then replaces the old one through a temp file and a rename, under
  the key file's lock. The backup holds the old token and keys. Delete
  the backup once the new key works.
- The running bot takes the new identity before its next poll.
  `RelayClient.reload` compares the key file with the identity in use, so
  this happens at most one long-poll wait later. The bot polls under the
  new id. Every session and event stream of the old id ends. A restart of
  the bot does the same.
- A phone keeps the relay URL, the install id, the client key and the
  bot's key that it took at pairing. The app does not yet take new ones
  from the bot. So today every phone pairs again after a rotation, in
  either mode. After `keep`, the owner removes the phone's old entry
  (Later work). `keep` is for the app that follows a rotation. Its device
  then needs no new pairing and no new approval.

The command prints the old and new install ids, what it kept and
dropped, and the backup's path as JSON. It prints the owner's steps on
stderr. Moving to another relay is a change of `url` in the relay block
and a restart. A rotation first leaves the old relay a token that names
an install no bot uses.

## For the web front end (A)

```python
# WebFrontend.start(), once the HTTP server thread runs (_start_relay):
self.relay = start_relay(cfg, self.loopback_url(), logger=log, notify=self._relay_notice)
# WebFrontend.stop():
if relay is not None: relay.stop()
```

`cfg` is the web block with `pair_token_file` resolved and `key_file` defaulted. A checks where the
key file lives first (Config, above). `_relay_notice(text)` posts the relay client's notices (a new
device) in the owner's DM channel through A's own `post`, which also pushes it. `loopback_url()`
names loopback even when `bind` is a wildcard (`0.0.0.0` reads as `127.0.0.1`, `::` as `::1`). A
bind on any other address leaves the relay off, since the client replays requests on loopback only.
Any failure is logged and the tailnet chat goes on.

`start_relay(frontend_cfg, local_base_url, *, logger=None, notify=None) -> RelayClient | None`
takes the `web` dict and the loopback base. A passes it only a `web` block read from the
owner-private `chat.json`, never one from `ea-config.json`, which the resident can write:
`relay_origin_access` and `url` are trust settings. It returns None when there is no `relay`
block, it is disabled, `cryptography` is missing or the config is wrong. It logs why, and the
web chat keeps working on the tailnet.

A also adds owner-only routes for the owner's web chat. The relay
forwards these only as the relayed owner routes (What the bot forwards;
the rest of `/api/relay/` is denied on the bot side). A refuses them,
and `/api/pair`, with 403 when a request carries `X-Tacitus-Relay`
outside those (`_relayed_owner_route`: the `X-Tacitus-Relay-Device`
mark equals `X-Tacitus-Relay`, and the device is own-origin and
approved):

| Route | Answers |
|---|---|
| `POST /api/relay/pair` | `{}` or `{"via": "own" or "relay"}` → `{"link", "qr", "expires", "origin", "bundle", "access"}`: `link` from `self.relay.new_pairing()` (version 2, with `b` when the bot has a bundle hash), `qr` the QR code's text (the same string), `expires` in Unix seconds, `origin` the `via`, `access` what the device may do once approved (`"all"` own, `"chat"` relay, which presses card buttons only with the owner's `cards`); own: 409 when the link would not open the bot's own origin (no `public_url`); relay: the link opens `<relay url>/`, 409 when the bot has no bundle hash; 400 for another `via` |
| `POST /api/relay/handoff` | `{}` → `{"code": "ABCDE-FGHJK", "expires", "pairing", "open", "access": "chat"}`: `self.relay.new_handoff(bundle, by=...)` (`make_handoff`: the pairing, the code, the blob left at the relay for the pairing's time left), `pairing` its id (the computer's device row carries it), `open` `self.relay.handoff_address()`; 409 with a plain reason when no relay runs, `hosted_app` is `""` or the bot has no bundle hash, 429 past a phone's two open codes or ten a day, 503 when the relay did not take the blob (the pairing goes again). Relayed (an own-origin phone): `by` is its id, and the owner's DM hears of it, without the code |
| `GET /api/relay/devices` | `self.relay.devices()` (`device_row`: id, name, paired_at, origin, pending, `code` while pending; for a relay-origin or hosted device `cards_allowed`, `bundle_verified` and, when verified, `release`; for a device set up by a handoff `handoff`, `by` and `pairing`). Relayed, the asking phone's row has `this_device: true` |
| `POST /api/relay/approve` | `{"device": <16 hex>, "cards"?: bool}` → `{"ok": true}`: `self.relay.approve(id, cards=...)`, the device's next request works, and a relay-origin or hosted device may press card buttons only with `cards` true (approving again changes it); 400 for a malformed id or `cards`, 404 for an unknown one. Relayed: 403 unless the device's `handoff` was started `by` the asking phone; the owner's DM names the phone and the device with its six-digit code |
| `POST /api/relay/revoke` | `{"device": <16 hex>}` → `{"ok": true}`: `self.relay.revoke(id)`; its sessions and its open event streams end at once (a stream with `err auth`), and its push subscriptions are dropped; 400 for a malformed id, 404 for an unknown one. Relayed: 403 unless the device's `handoff` was started `by` the asking phone |
| `GET /api/relay/status` | `{"enabled": bool, ...self.relay.status()}` (install_id, relay_url, bot_public, client_key, sign_public, connected, last_ok, last_error, sessions, streams, devices, pending), and how "Add a device" can pair: `pair_own` (a link to the bot's own origin), `pair_relay` and `bundle` (the bundle hash signed now, or null), `handoff` (the handoff route would work now) and `hosted_app`; `{"enabled": false, "handoff": false, "hosted_app": ""}` with no relay running |
| `POST /api/relay/attest` | `{"bundle": <64 hex>}`, only with `X-Tacitus-Relay` (400 otherwise): `self.relay.attest(device, hash, release)`; 200 `{"ok": true, "bundle_verified": true, "release"}` for the bundle the bot signs now, 409 `{"error", "bundle_verified": false}` for another (the record then says false), 404 for an unknown device. It grants nothing |

With no relay running the others answer 404. `RelayClient.level(device)`
is `"all"` for an own-origin device. For a relay-origin or hosted one it
is `BUNDLE_ACCESS` (`"chat"`) when it was paired against the bot's signed
bundle, attested or not, else `relay_origin_access` for a relay-origin
one and `"off"` for a hosted one (`"off"` keeping it out). Either is
`"all"` when `cards_allowed` (never at `"off"`).
`WebFrontend.bundle_hash()` is the bundle hash signed now. A front end
that is not serving (the owner's CLI) signs with the key file's key, so
it gets the serving bot's hash for the same files. A push subscription
records the relay device it came through (`X-Tacitus-Relay`), or the
device the app names when it subscribes on the tailnet. The pusher drops
a subscription whose device is no longer paired, so a device removed with
the CLI loses its subscriptions at the next push. `/api/me` gains `relay`
(the client runs) and `card_actions` (false for a request marked
`X-Tacitus-Relay-Cards: deny`, or relayed without `allow`). The app greys
out a card's buttons on such a phone. It also says `owner_routes`
(`"all"`, `"handoff"` or `"none"`, What the bot forwards) and `handoff`
(whether "A computer" works from this device now), so the app shows only
what the device reaches.

One invariant binds A and C: a request marked
`X-Tacitus-Relay-Cards: deny` never confirms a card. The bot side already
refuses its card actions. The web front end and the shadow composite must
also never resolve its message text as a typed card code. Without this, a
relay-origin device at `"chat"` could type `send K7Q2` and reach the Send
gate. Nothing resolves web text as a code today. The invariant keeps it
that way.

In own-origin mode, A's `Content-Security-Policy` on its pages names the
relay in `connect-src`. This happens whenever an enabled `relay` block
names a URL with a plain origin (a scheme, a host, a port) and a plain
path. The origin alone produces
`connect-src 'self' https://relay.example.net`. A path produces a prefix
for a relay under a path of a shared host, as in
`connect-src 'self' https://host.example.net/relay/`. Anything else adds
nothing.

## For the web app (B)

- The app has one transport interface with two implementations. `api(method, path, body)` returns a
  `Response`. `events(since, sink)` opens the event stream. `DIRECT` uses `fetch` on the base path
  and `EventSource`. The relay transport wraps each call. It sends `POST /r/{install}/c` with
  `X-Relay-Key` and `credentials: 'omit'`. It opens the answer and builds the `Response`. It opens
  the stream with a ticket. At start, and on each reconnect, a browser that holds a pairing asks
  `GET <base>/api/me` (four seconds at most). A 200 keeps the direct transport. Anything else takes
  the relay. Without a pairing nothing changes.
- On the bot's own origin the relay is never the last word. While the bot's own copy of the app
  runs on the relay, it asks `GET <base>/api/me` again (ten seconds at most): when the chat has
  started, after 2, 5 and 15 seconds, then every minute, and at once when the page comes back to
  the screen or the network changes. A hidden page asks nothing; it looks every five seconds
  whether it is shown again, so the tries go on in a browser that sends no event for that. A pick
  that leaves the direct transport after a failed call waits two seconds before the first try.
  The first 200 moves the app to
  the direct transport. The app takes that `/api/me` as what the bot allows now, shows the owner's
  rows again, and opens the event stream on the direct transport from the last event it saw. An
  event that arrives twice is dropped by its number, so the move loses none and repeats none. The
  move changes only the way this browser asks. The API signs each direct call in as before. The
  bot allows a relayed call exactly what it allowed before. A copy on the relay's origin, and the
  hosted app, never ask: no bot answers there.
- On the relay on the bot's own origin, the app says which path it uses. A note says "On the
  away-from-home connection. Some buttons need your own network." with "Try my own network". The
  note goes after eight seconds or on a tap. It comes back when the bot refuses a relayed call
  with a 403. Settings has the same button under its connection line. A try that fails says "Your
  own network does not answer from here."
- A 401 from `GET <base>/api/me` means the bot is there and this browser is not signed in to it.
  The chat still runs on the relay. The note says so and offers "Sign in", and Settings offers
  "Sign in on my own network". The sign-in form then has "Not now", which returns to the chat.
  Any other answer that is no 200 is said with its status: "Your own network answered with an
  error (503)."
- A move to either transport takes that transport's `/api/me` first and opens the event stream
  next. The check for a new release runs beside the stream. Until that check ends well the app
  names the release it checked before, so a check that fails runs again at the next look.
- WebCrypto has every primitive the app needs: `deriveBits` with `X25519` and with `HKDF`, and
  `AES-GCM` with a 128-bit tag. The byte layouts above, and `relay_crypto.py`, are the reference.
  The app reproduces `tests/fixtures/relay_vectors.json` byte for byte in headless Chromium (and in
  WebKit where Playwright has it). The app stores the device key pair, the relay, the install, the
  client key and the bot's public key in IndexedDB (`tacitus-relay`). Web Storage holds none of it.
  The app stores the private half as PKCS#8 bytes and imports it as non-extractable for use. WebKit
  (the iPhone's home-screen app) does not return an X25519 CryptoKey from IndexedDB. A key stored as
  a CryptoKey was lost at the next launch. The app makes ephemeral keys non-extractable and never
  exports them.
- On a link with `#tr2=` (or `#tr1=`), remove the fragment, then pair (Pairing, above), and show the
  pairing code until the phone's requests work. On the relay's copy, refuse a link without `b`, and
  stop on a full-page notice before making a key when `verifyBundle` is missing.
- Open an answer only as the answer to its own request (kind `res`, the request's frame id). Open an
  event only as part of its own stream (kind `sse`, the `open` frame's id).
- The event stream counts as down only to reopen it. The live dot and the Settings line read
  "Reconnecting" while it opens again. They read "Not connected" only once it has been down for ten
  seconds (docs/webchat.md, The web app). A page hidden for five minutes closes its stream. The
  relay keeps eight streams per install. When the page comes back into view, it opens one at once
  from the last event it saw.
- On `err` `session`, `replay` or `bad`, say hello again and retry a GET once. The app does not send
  a POST or a PATCH again. An `err` frame is not sealed. The relay can forge one after the bot ran
  the request. The app says instead that the bot may have it, and to look before sending again. On
  `auth`, show "Tacitus did not accept this device" and keep trying. Never drop the keys over an
  `err` frame. A 403 marked `pending` shows the pairing code again. A phone whose `/api/me` says
  `card_actions: false` sees card buttons greyed out with "Approve this in Tacitus on your computer"
  ("on your phone" on a computer; unless the owner allows card buttons for it there). A 403 from a
  card action says the same.
- A stored file comes through the transport as a blob. A blob page has the app's origin. So only a
  png, jpeg, gif or webp keeps its type (an image shows from it). Anything else, an SVG or an HTML
  file among them, is `application/octet-stream`. Every link to a blob downloads it, never opens it.
  An upload through the relay is at most 10 MB. All the files of one send go together in one request
  (docs/webchat.md, Attachments).
- A push subscription names this browser's relay device, if it has one.
- The service worker leaves the relay's routes (`/r/<install>/...`) and any path ending in
  `/healthz` to the browser, like the API.
- The relay's copy of the app (a page on the relay's origin) runs the chat only after its check of
  its code (docs/webchat.md, Code integrity). It fetches the manifest through `/api/bundle`. It
  checks the manifest against the pairing record's `bundle` (the QR code's hash, first time) and
  `signKey` (after). The service worker checks each file. It fetches each file it lacks (a new
  release, after the first check) from the bot through `GET /api/app/<file>`. Then it sends
  `POST /api/relay/attest` (Pairing, step 6). Without the hash, or with a check that cannot run or
  does not match, it stops on a full-page notice ("Tacitus stopped") and opens no stream. The card
  buttons stay greyed out until the owner allows them for the device. The bot's own copy checks on
  its own origin, after start-up, and does not attest.
- The bot's own copy, when it runs over the relay, takes a new release through it after start-up. It
  fetches the manifest through `/api/bundle`. It fetches `GET /api/app/<file>` for each file its
  service worker lacks. The page checks each file against the manifest, and the worker checks it
  again. Then it shows "Tacitus updated. Close the app and open it again." It attests nothing. A
  mismatch keeps nothing and goes to `/api/diag` (docs/webchat.md, Code integrity). The relay's copy
  takes a new release the same way, at every start before the chat, and attests the new hash.

## The paid tier and what stays AGPL

Everything in this repository is licensed under AGPL-3.0. This includes
the relay server, the bot side, the protocol, and the web app. Anyone
can run their own relay (see below). A self-hosted relay does not need
an allow file.

The paid tier covers the operation of the hosted relay. This includes its
domain and TLS, its uptime and monitoring, abuse handling, capacity, and
keeping its copy of the web app current. The paid tier does not withhold
any feature from the code. The price is per install. Activation is one
line in the allow file. No account exists in the relay. Payment lives in
a separate billing system. The billing system maps one subscription to
one install id. The install id is not a secret. Under AGPL section 13,
the hosted relay must offer its source to its users. Running the
published code unchanged and stating which version is used satisfies this
requirement. It also lets anyone check what the relay does. An
organisation that wants to run a changed relay without publishing the
changes can ask for a commercial license (CONTRIBUTING.md, "Contributor
license").

## Running the relay

This design is sized for one maintainer. It runs on one small VM as one
Python process. It uses no database and holds no state worth backing up.
The relay uses one thread per connection. This serves on the order of a
thousand online installs. Each install uses one long-poll, plus open
phone streams. Past that limit, the same protocol moves to an asyncio
server. This change requires no change to bots or phones.

**The hosting rule.** IndexedDB is per origin. A browser gives a paired
phone's key to every page of the origin that holds it. Therefore, a
relay serves the app (`--static`, `relay/install.sh --with-app`) only on
a hostname of its own. Nothing else runs on this hostname. Never run the
relay on a vhost it shares with other pages, such as a lab site or a
dashboard. A relay under a path of such a host runs without `--static`.
It serves no app, and only own-origin devices exist. `relay/install.sh`
installs it so unless `--with-app` is given. Keep the relay host off the
tailnet. Alternatively, keep it from the bot host with the tailnet's
ACL. The relay only ever needs the bot to dial out.

**The release rule.** A relay that serves the app (`--with-app`) serves
the release that its installs run. The copy it serves is the pinned
commit's `webui/`. A relay-origin phone takes this copy at pairing only
when it matches its own bot's signed manifest (docs/webchat.md, Code
integrity). The relay serves no manifest. The phone gets the manifest
from the bot through the sealed channel. After pairing, the phone takes
each new release from its bot through the sealed channel. Therefore, a
relay and a bot out of step stop no paired phone. This applies if one is
updated and the other is not yet, or if a relay has installs on several
releases. Pairing needs them on one release. A new phone refuses a
relay's copy of another release with the error "Tacitus stopped" and the
file that differs. The phone opens once both run the same release. The
auto-update channel keeps the relay host and the bot on one release
(docs/updates.md: the bot's updater and the relay's
`tacitus-relay-update.timer` follow the same channel). The relay serves
`sw.js` with a policy of its own (`WORKER_CSP`). This policy lets the
worker's loader run the code it kept.

**The healthz rule.** `/healthz` gives its counts, such as online
installs, streams, and queued bytes, only to a request from the relay
host itself without `X-Forwarded-For`. The counts tell when an install
is online. Monitor `http://127.0.0.1:8471/healthz` on the host. Through
the proxy, the nginx block answers `/relay/healthz` with 404. The relay
itself would answer `{"ok": true}` alone.

`relay/install.sh` does steps 2 to 4 and 6 on a host that has git and
Python 3.9 or newer, as root and idempotently. It installs a commit you
name (`--commit <40 hex>`; the clone is checked against it), never the
tip of a branch: the repository takes outside pull requests. `--tag
vX.Y.Z` is taken only when `git verify-tag` passes against the release
key in `/etc/tacitus-relay/release-key.pub`, or else the key the updater
pinned in `/var/lib/tacitus-relay/release-key.pub`. It writes the units
itself, never from the clone. `--install-id <id>` adds an install to the
allow file. By default it also writes `tacitus-relay-update.service` and
`tacitus-relay-update.timer` (the text of the files in `relay/`) and
enables the timer: every hour, at a random minute, the relay installs
the newest signed release on its channel with that release's own
`install.sh --tag` (docs/updates.md, "The relay host").
`--no-update-timer` leaves the updater out and removes an installed one.
An update keeps what the relay serves: with neither `--with-app` nor
`--without-app` the script keeps the `--static` choice of the unit it
replaces. `relay/snippets/nginx.conf` is the proxy block for step 1,
under the path `/relay/` of an existing HTTPS vhost, so the relay URL is
`https://<host>/relay`; `relay/snippets/nginx-http.conf` holds the rate
zones and the key check it names, for nginx's `http` block.

**The nginx rule.** nginx includes the script's copies of the snippets in
`/etc/nginx/tacitus-relay/`. It never includes the files in the clone.
The updater replaces the clone at any hour. A config that changes under a
running nginx fails only at its next reload or boot, with nobody there to
see it. The script installs `nginx-http.conf` as
`/etc/nginx/tacitus-relay/http.conf` and `nginx.conf` as
`/etc/nginx/tacitus-relay/server.conf`. It gates every change with
`nginx -t`:

- A snippet that matches the installed copy is left alone. The script
  runs no `nginx -t` and no reload.
- A changed snippet goes in place. The script runs `nginx -t`. When it
  passes, nginx reloads, if nginx is running.
- When `nginx -t` fails, the script restores the previous files and runs
  `nginx -t` on them again. The script prints both results and nginx's
  own error lines, and exits non-zero. It does this after it updates the
  relay's own unit. When run by hand, the relay runs the new release and
  nginx keeps the config it had. Under the updater, a non-zero exit
  counts as a failed release. The updater switches the relay back to the
  previous release and holds the new one back (docs/updates.md, "The
  relay host"). This keeps the relay and its nginx config on one release.
- The script reads `/etc/nginx` for `include` lines that name
  `/opt/tacitus-relay/src/relay/snippets/`. It prints them with the two
  lines to put in their place. It edits no file of the operator's. When
  no `include` names `/etc/nginx/tacitus-relay/` yet, it prints the two
  lines to add.
- With no nginx on the host, the files go in untested. `--no-nginx`
  writes nothing under `/etc/nginx`, runs no nginx command, and prints
  where the release's snippets are. Later runs keep this setting
  (`/etc/tacitus-relay/no-nginx`) until `--nginx` is given.

If the gate fails, read the lines it printed. Run
`journalctl -u tacitus-relay-update` to see the output of the updater
run. Then fix whatever `nginx -t` names. The problem may be a directive
that this nginx does not recognize. It may be a zone that an older copy
of a snippet (in `/etc/nginx/conf.d/`, for example) defines a second
time. If the second `nginx -t` also fails, the fault is elsewhere in
nginx's configuration. Then, as root, run the release's
`relay/install.sh --tag <vX.Y.Z>` again from a checkout of it. The gate
runs again. Nothing changes nginx until the gate passes.

Operator steps (the maintainer, for the hosted relay):

1. A VM with a public DNS name, and nginx (or Caddy) for TLS in front of `127.0.0.1:8471`, on the
   same host. With nginx, after step 2: put `include /etc/nginx/tacitus-relay/http.conf;` in the
   `http` block and `include /etc/nginx/tacitus-relay/server.conf;` in the HTTPS server block (the
   script prints both lines), then `nginx -t` and reload. Never include the files in
   `/opt/tacitus-relay/src`. Remove any copy of a snippet made before
   (`/etc/nginx/conf.d/tacitus-relay-http.conf`, for example). Two copies define each zone twice.
   The block takes `/relay/` with `^~`, streams without buffering, reads for 120 s (past the
   long-poll's wait), appends the client's address to `X-Forwarded-For` (the relay meters new
   installs per address), ignores the relay's `X-Accel-*` headers, hides its `Set-Cookie` and
   `Service-Worker-Allowed`, answers `/relay/healthz` with 404, refuses a bot poll without
   `Authorization` and a phone POST without `X-Relay-Key`, allows 16 MiB on the two frame routes and
   8 KiB elsewhere, limits each address, and keeps no access log. Another server must do the same
   (install with `--no-nginx`). Caddy streams with `flush_interval -1`.
2. As root, from a checkout of the release you mean to run:
   `relay/install.sh --commit <sha> --install-id <id>`. It makes the system user `tacitus-relay` (no
   login), clones that commit into `/opt/tacitus-relay/src`, checks it, and copies `relay_server.py`
   to `/opt/tacitus-relay/` (and `webui/` only with `--with-app`).
3. The script writes `/etc/systemd/system/tacitus-relay.service`:
   `python3 -I /opt/tacitus-relay/relay_server.py --bind 127.0.0.1 --port 8471 --allow-file /etc/tacitus-relay/installs.txt`
   (`--static /opt/tacitus-relay/webui` only with `--with-app`) as that user, `Restart=always`, its
   stderr (the access lines) to the journal. The unit reaches no address but localhost, holds no
   capability, sees a read-only system, private users and devices, runs under a system call filter,
   and is capped at 768 MiB, 2,200 tasks and 4,096 open files (`systemd-analyze security` scores it
   0.9).
4. A monitor on `http://127.0.0.1:8471/healthz` on the host.
5. At each release the timer installs it, nginx's part only past `nginx -t` (The nginx rule, above).
   With `--no-update-timer`, run the script again with the release's commit.
6. For each subscription, add its install id to the allow file (`--install-id`, or one per line in
   `/etc/tacitus-relay/installs.txt`). Remove it when the subscription ends. The relay reloads the
   file on change.

## Running the hosted app

The hosted app is the Pages site of the public repository
`tacitus-ai/tacitus-ai.github.io`. See "The hosted app" above for what
its workflow verifies and publishes. Everything in that repository comes
from `hosted/` in this repository. `hosted/README.md` becomes the
repository's README and states this in plain words. The site runs on no
host of ours.

Operator steps (the maintainer performs these once):

1. Create the public repository `tacitus-ai/tacitus-ai.github.io`. Place
   `hosted/deploy.yml` as `.github/workflows/deploy.yml`. Place
   `hosted/build.py` and `hosted/README.md` at the top of the repository.
2. Copy this repository's `.release-key.pub` to the new repository as
   `release-key.pub`. This file is the site's trust root, just as
   `release_key` is an install's trust root. A release key change reaches the
   site only when the maintainer adds the new line to that file
   (docs/updates.md, "The trust root").
3. Write `relays.json`. This is a JSON list of the relay URLs that a computer
   asks for during its setup, in order. Each URL has the form
   `https://<host>/relay` with no slash at the end (see
   `hosted/relays.json.example`). A bot whose relay is not listed adds
   `?relay=<its relay>` to the address it shows.
4. Go to Settings > Pages > Source and select GitHub Actions.
5. Add a branch ruleset on `main`. Block force pushes and restrict deletions.
6. Keep write access to the owner's account alone (see "The hosted app", "What
   it is trusted for"). No other member, team, bot account, deploy key, or
   token may have write access. No other repository of the organization may
   have Pages.
7. Go to Actions > deploy > Run workflow.
   `https://tacitus-ai.github.io/release.txt` then names the release the site
   serves. Each later run publishes a newer signed release within the hour and
   does nothing otherwise.

A copy hosted elsewhere works the same way. Set its address in
`hosted_app` of the bot's `relay` block. The `SITE_URL` variable of
that repository tells the workflow where to read `release.txt`.

## Owner steps

These steps apply to an install that uses the hosted relay or the
owner's own relay. `<code>` is the install's code tree. After
hardening, this path is `/opt/ea-system`. Run each command
as the owner. Tailscale is optional. These steps do not require
Tailscale.

1. Create the key file:
   `python3 <code>/scripts/webchat-relay.py init --key-file ~/.ea-private/webchat-relay.json --relay-url https://<relay>`.
   The command prints the install id and the `relay` block.
2. Hosted relay only: give the install id at sign-up so the operator activates it. A relay of your
   own serves the app with `relay/install.sh --with-app`, on a hostname of its own, at the release
   your bot runs (Running the relay).
3. Add the `relay` block to the `web` block of `~/.ea-private/chat.json`. Include `url` and
   `install_id`. You can leave out `key_file` when the file is `webchat-relay.json` in the private
   directory. You can leave out `public_url` when you have no tailnet.
4. Restart the bot: `sudo systemctl restart ea-chat-bot`. The log says `relay: connected`.
   `GET /api/relay/status` in the web chat says `"connected": true`. The doctor's `web chat: relay`
   row reads the same route and says connected, the last exchange's age, the paired devices, and the
   ones waiting. It warns when the client has not been connected for ten minutes, while a device
   waits for approval, and on a key file another user could read.
5. Open the web chat on the bot's machine itself: `http://127.0.0.1:8470/chat/` (the web block's
   `port` and `base_path`). Paste the pairing token from `<private dir>/webchat-pair.token` when it
   asks (docs/webchat.md, Identity and auth).
6. Open the menu, tap Settings, then Devices, then "Phone not on your network", and scan the code
   with the phone's camera. The phone opens the app from the relay, pairs, and shows "This phone
   waits for approval" with a six-digit code. Your DM gets a notice with the device's name and code.
   Under "Add a device" the new phone waits with its code. Tap Approve only when the two codes
   match. If a device you do not know waits there, tap Remove. Leave
   "Allow card buttons on this phone" off (step 7). The phone then checks its code against the bot's
   and opens the chat. It reads and chats, and the list shows no "app not checked" beside it. If it
   says "Code verification unavailable", or "Tacitus stopped" with a file name, the relay and the
   bot run different releases. Update the one that is behind (docs/updates.md) and open the app
   again. Never send a pairing link through chat or mail. Whoever opens it first gets the pairing.
   Add the app to the home screen. It works anywhere through the relay.
7. Card buttons (Send, Create) on that phone are off. Whoever runs the relay serves the phone's
   code. A dishonest relay can read its chat and type as you, at pairing and at each update of the
   app on the phone. With card buttons on, it could also press Send. When you accept that for one
   phone, tick "Allow card buttons on this phone" beside it under "Add a device", or run
   `python3 <code>/scripts/webchat-relay.py approve --key-file ~/.ea-private/webchat-relay.json --device <id> --cards`
   (`show` lists the ids). Untick it, or run `approve` without `--cards`, to take them back. Without
   them, you press card buttons in the web chat on your computer.
8. With Tailscale you may pair on the tailnet instead. With `public_url` set, open Settings,
   Devices, "Another phone" on the web chat's tailnet address while the phone is on the tailnet and
   signed in. That link opens the app on the bot's own origin. That phone runs code from the bot,
   never from the relay, and works off the tailnet through the relay too. Without the UI,
   `python3 <code>/scripts/webchat-relay.py pair --key-file ~/.ea-private/webchat-relay.json --public-url https://<host>.ts.net/chat`
   (own origin) or `pair --key-file ... --relay-origin` (the relay's copy, with the bundle hash)
   draws the QR code on the terminal (`--print-link` prints the link). `show` lists each device's
   origin and, for a relay copy, whether its code is verified and its card choice.
   `approve --device <id>` (with `--cards` for card buttons on a relay copy) lets it in.
9. A lost phone: tap Remove beside it under "Add a device", or run
   `python3 <code>/scripts/webchat-relay.py revoke --key-file ~/.ea-private/webchat-relay.json --device <id>`
   (`show` lists the ids). Remove in the UI ends its sessions and its open event stream at once and
   drops its push subscriptions. With the CLI, the bot sees the change at the phone's next frame and
   drops the subscriptions at the next push. A subscription made before this change names no device.
   Revoke it under Settings, Notifications, or replace the pairing token, which drops them all. The
   client key in the phone's links stays valid. It lets a holder spend the relay's limits for this
   install, not reach the bot. Step 10 retires it.
10. A pairing link that leaked, or the links of a removed phone:
    `python3 <code>/scripts/webchat-relay.py rotate --key-file ~/.ea-private/webchat-relay.json --devices drop`
    (Rotation). It prints the new install id. Give it to the hosted relay's operator. Set it as
    `install_id` in the relay block when the block pins one. Then pair each phone again. The running
    bot takes the new key within a minute. A restart works too.
11. A computer off the tailnet: on a device already signed in (the web chat on the tailnet or on the
    bot's machine, or an approved phone set up on the tailnet), open Settings, Devices, then "A
    computer". It shows a code and an address. On the computer, open the address and type the code.
    The computer shows a six-digit code, and Approve appears beside it on the first device. Tap it
    only when the codes match. Without the UI,
    `python3 <code>/scripts/webchat-relay.py handoff --key-file ~/.ea-private/webchat-relay.json`
    prints the code and the address. `show` and `approve --device <id>` let the computer in. The
    code works once, for ten minutes. Never send it through chat or mail. The computer reads and
    chats. Card buttons on it stay off until you allow them, as for a phone paired through the
    relay. `"hosted_app": ""` in the relay block turns this off.

## Later work

- Kept-alive connections on the bot side. An asyncio relay for more than
  about a thousand installs.
- A version field in `/api/me`. A relay copy whose code does not match
  can then report both releases, not only the file that its check names.
- The app follows a rotation. On the tailnet, it reads
  `/api/relay/status`. When the bot's key matches the key the app holds,
  the app takes the new relay URL, install id and client key in place. A
  device that `rotate --devices keep` kept does not need a new pairing.
  Until the rotation is complete, `keep` preserves only the bot's key and
  the device records.
- A check of the app's code outside the page, such as a browser extension
  that follows the Code Verify pattern. A relay that serves changed code
  on purpose cannot pass this check.
