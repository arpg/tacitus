# The brand

Tacitus is the engine. A product built on it can give the thing a person
meets a name of its own, and say "Powered by Tacitus". The brand is where
that name lives. With the engine's default brand nothing changes: every
surface says "Tacitus", as before.

## The contract

A brand is five plain strings:

```json
{"product": "Tacitus", "assistant": "Tacitus", "engine": "Tacitus",
 "tagline": "Email, scheduling and paperwork, off your plate.",
 "home_url": "https://arpg.github.io/tacitus/"}
```

| Key | What it names | Where a person sees it |
|---|---|---|
| `product` | the thing | the app's title, its Home Screen name, the menu's name, "A new version of `<product>` is ready", the status light |
| `assistant` | the assistant | the label on its messages, "Ask `<assistant>`", "`<assistant>` replied", "`<assistant>` is working on it", the composer, the empty notes |
| `engine` | the engine, "Tacitus" in practice | "Powered by `<engine>`" at the foot of the menu, only when the product has another name |
| `tagline` | one line on what the product does | free for a product's own pages |
| `home_url` | the product's web page | free for a product's own pages |

Each value reaches HTML (as text), push notifications and chat text, so
each one is checked:

- A name (`product`, `assistant`, `engine`) is 1 to 24 characters of
  letters, digits, space, hyphen, apostrophe or period, and starts with a
  letter. Letters of any script count; a decomposed letter is taken in
  its composed form (NFC).
- `tagline` is 1 to 80 characters, with no angle bracket and no control
  character (bidirectional controls included).
- `home_url` is `https`, at most 200 printable ASCII characters, with a
  host and no user name or password, and no angle bracket, quote,
  backtick, brace, vertical bar, caret or backslash.

A value that fails its check falls back to the default for that key
alone, and the process logs it once (stderr). A key left out falls back
the same way. Nothing in `preprocessor/brand.py` raises into a caller.

## Where the file lives

| File | What it is | Who writes it |
|---|---|---|
| `config/brand.json` in the repository | the engine's default | the engine |
| `brand.json` in the owner-private directory (`~/.ea-private`, `owner_trust.private_dir()`) | the install's own brand | the owner: `python3 preprocessor/brand.py install FILE` |
| `~/.ea/config/brand.json` | the copy the resident reads | the bot, with the resident's access |
| the file `EA_BRAND_FILE` names | a brand for install time and for tests | whoever sets the variable |

For each key, a process takes the first valid value from: the file
`EA_BRAND_FILE` names, when it is set, else the install's own file (see
below); then `config/brand.json`; then the same values built into
`brand.py`.

**An owner process** (the bot, the crons, the mail mediator) takes the
install's brand only from the owner-private `brand.json`, after the owner
checks on its directory and on the file (owned by the owner, not a link,
not writable by another user). It never reads the copy in `~/.ea`: the
resident can write that copy, and an owner process takes nothing from the
resident's space on trust (docs/security-model.md, Owner trust rules). A name
the resident chose would otherwise reach the owner's push notifications
and the app's title. `EA_BRAND_FILE` is not one of the settings
`~/.ea/.env` may give an owner process, and an owner process applies the
same owner checks to the file it names.

**A resident process** (a chat turn, a scheduled run, the install
overlay's render) cannot read the owner-private directory, and never opens
a file there: it reads the copy, `~/.ea/config/brand.json`, and refuses
an `EA_BRAND_FILE` that points into the owner-private directory. The bot
writes the copy at its start and keeps it in step after chat turns
(`brand.sync_view`, through `owner_staged.sync_views`), the way the
autonomy tiers and the privacy rules keep theirs. A change made to the
copy changes nothing an owner process shows, and the bot overwrites it.

The setup copies `config/brand.json` into `~/.ea/config/` with the other
templates; with the default brand the bot leaves that copy as it is.

## What reads it

- **The bot's own text**: the status light, Home's lines and items, the
  case and commute surfaces, the Models page, the thread states, and the
  chat bot's replies take the names from `brand.py`. Code that names the
  engine or the project (a log line, a header such as `X-Tacitus-Relay`,
  the published sign-in app's name) keeps "Tacitus".
- **botcore**: `botcore.chat.names` holds the names the chat shows. The
  EA's chat package gives it the brand (`names.use`) before any platform
  module loads. Push titles, the thread states and the web front end read
  it.
- **The web app**: `/api/me` carries `brand`: `product`, `assistant`,
  `engine`, `powered_by` ("" when the product goes by the engine's name)
  and `manifest`. The app's files under `webui/` stay the same on every
  install, so a copy of the app from the relay still matches the bot's
  signature (docs/webchat.md, Code integrity). The app puts the names in
  at run time, as text only: the title, the menu, the welcome, the
  labels, every sentence that names the product or the assistant. When
  the names are not the engine's own, it keeps them in this browser
  (`tacitus-brand`), so the next start shows them before the bot answers;
  with the default brand it keeps nothing. A device that never reached
  the bot shows the engine's names on its setup screens.
- **The prompts**: lines that only the model reads (the conversation
  index's hand-off notes, an escalation's "What Tacitus holds") keep the
  engine's name. The conversation index names the web chat's channels as
  the app does, Ask `<assistant>` among them.
- **The Home Screen name**: when the product has a name of its own, the
  bot writes `brand.webmanifest`, the app's `manifest.webmanifest` with
  the product's name, and signs it with the app's files, as it does
  `headers.json`. `/api/me` names it as `manifest`, and the app points its
  manifest link at it. The page sets `apple-mobile-web-app-title` too.
- **The assistant**: the install overlay (`install_overlay.py`, rendered
  into `CLAUDE.local.md`) says "Ask `<assistant>`" for the web chat, and,
  with a brand other than the default, one line with the names the user
  knows. `CLAUDE.md` does not change.

The service worker's own refusal page says the product's name: each
start of the signed app tells the worker the name `/api/me` gave
(`{product}`), and the worker keeps it beside the trusted manifest in
Cache Storage. Until a start has told it, the page says "Tacitus". The
title a push shows when it carries none stays "Tacitus": the bot gives
every push and every clear a title (the product's name when it has no
other), and a push reads nothing from Cache Storage.

## Setting a brand

As the install's owner, at a terminal:

```bash
python3 preprocessor/brand.py check my-brand.json     # each refused value, by key
python3 preprocessor/brand.py install my-brand.json   # writes ~/.ea-private/brand.json, then the copy
python3 preprocessor/brand.py show                     # the names this process sees
```

Then restart the bot. Modules that build their text at import read the
names once, so a change shows from the bot's next start.
