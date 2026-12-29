# macOS native accounts

- **Status:** the calendars and the mail are wired in, read only: with
  `calendar.backend` `macos` the briefing, the times Tacitus offers and
  the calendar commands read the calendars on the Mac, and with
  `mail.backend` `macos` the briefing and the mail commands read the mail in
  Mail. Setup lists them as "Not yet"; "Read the calendars on this Mac" and
  "Read the mail on this Mac" say how to turn them on by hand. Both are tested against
  a fake helper; no real account has been read on a Mac. "Design for the native
  backend" below is the plan for the product; "First tests on a Mac" is
  the order to try the helper in. The helper is Tacitus.app, which only
  reads and runs in its own sandbox; CI builds it and runs it on a Mac
  with no account ("The helper"). GitHub builds the app that a Mac gets,
  and `scripts/native_app.py` puts it there and keeps it current ("The
  build on GitHub", "The app on a Mac"). Setup runs it when an account of
  this Mac's Mail is picked, which it does not offer yet.
- **Asked for by:** a Mac user who wants Tacitus to use the accounts the
  Mac already has, the way Mail and Calendar do, instead of an Azure app
  registration and a Google Cloud OAuth project.
- **Code:** `preprocessor/native_accounts.py` (the protocol, the clients,
  the scope, the doctor rows), `preprocessor/availability.py` (other
  people's free/busy), `deploy/macos/tacitus-native/` (the helper app and
  its launch agent), `scripts/native_app.py` (the app on a Mac),
  `.github/workflows/mac-helper.yml` and
  `scripts/dev/mac_helper_record.py` (the build and its record),
  `tests/test_native_accounts.py`, `tests/test_native_app.py`,
  `tests/test_mac_helper_release.py`,
  `tests/test_native_helper_app.py`, `tests/test_native_helper_live.py`,
  `tests/test_mac_calendar.py`, `tests/test_mac_mail.py`,
  `tests/test_availability.py`.
- **Companion:** [model-routing.md](model-routing.md), the per-task local
  or hosted model table the same user asked for.

## In one paragraph

The owner signs in to Exchange, Google and iCloud once, in System
Settings > Internet Accounts. Mail and Calendar then use those accounts
with no registration anywhere. The native backend lets Tacitus do the
same: EventKit for every calendar, Mail.app scripting for mail, and the
Contacts framework for people. There is no app registration, no OAuth
token on disk, and no token for the mediator to guard: the owner's login
session is the credential. The trust model does not change. The resident
still calls `graph_actions.py`, the mediator still decides SAFE or GATED,
and a send still needs the owner's click. Only the client under the
mediator changes. Other people's free/busy is a separate choice, the
**availability provider**, because nothing on the Mac can read it.

## The three settings

| Key (`ea-config.json`) | Values | Default | What it picks |
|---|---|---|---|
| `mail.backend` | `graph`, `gmail`, `macos` | `graph` | Where mail is read and drafted |
| `calendar.backend` | `graph`, `google`, `macos` | `graph` | Where the owner's calendars are read and written |
| `availability.provider` | `graph`, `owa`, `none` | `graph` | Whose free/busy the solver can read for other people |

`graph` keeps today's behaviour: Outlook through Microsoft Graph, with the Gmail
and Google accounts beside it. `gmail` and `google` read one Google account's
mail and calendar instead (docs/SETUP.md "Gmail, with no Microsoft account"). The
resident writes `ea-config.json`. Owner processes read the choice from the
owner-private `~/.ea-private/accounts.json`. On a Mac without that file, they
read `~/.ea-private/native-accounts.json` instead (its `backend` block;
`preprocessor/accounts.py`, "Where the choice is read"). A file that is there
and cannot be read is an error, never the default: no mail and no main calendar
is read, and the status light says so. None of the three values
widens what the resident may do. The verb gate is the same on every backend.

**The Mac default once setup offers it:** `mail.backend` `macos`, `calendar.backend`
`macos`, `availability.provider` `owa`. The long-term path for free/busy,
and for registration-free Graph and Google on every platform, is one
Tacitus app per provider ("The long-term path").

## What Apple gives a local app, and what it does not

The request listed the facts to build on. Each fact was checked
against Apple's documentation. Two of them do not hold: rows 4 and 5.

| # | Fact | Source |
|---|---|---|
| 1 | No API hands an app the credentials behind Internet Accounts. The Accounts framework, the one API that exposed account objects, is deprecated: "contact the provider of the service you integrate with". | [S1] |
| 2 | Internet Accounts turns each app on or off per account ("Turn on or off any feature you want to use with the account"). That is the owner's first filter on what Tacitus can see. | [S2] |
| 3 | EventKit reads and writes events on every calendar Calendar shows, behind one prompt. `requestFullAccessToEvents` (macOS 14) needs `NSCalendarsFullAccessUsageDescription`. Sources are `exchange`, `calDAV` (Google and iCloud), `local`, `subscribed`. | [S3] [S4] [S5] |
| 4 | **EventKit cannot invite.** `attendees` is read-only: "it is not possible to add attendees with Event Kit". `EKParticipant`: "EventKit cannot add participants to an event nor change participant information." The request's "write attendees, invitations" does not hold. | [S6] [S7] |
| 5 | **EventKit has no free/busy for other people and no RSVP.** `EKEventStore` has no such method; it searches only calendars on the device. | [S8] |
| 6 | Calendar.app's own scripting can add an attendee to an event. Apple's guide does not say whether Calendar then sends the invitation. | [S9] |
| 7 | A date-range query covers at most four years. An event's identifier "most likely changes" when its calendar changes; Exchange external identifiers differ between devices. | [S10] [S11] [S12] |
| 8 | Mail has no public framework. A local app drives it with Apple events, behind the Automation permission; `NSAppleEventsUsageDescription` is required, and Apple's own example is Mail's local database. | [S13] |
| 9 | JavaScript for Automation runs under `osascript` and filters Mail's messages with `whose` clauses (`Mail.inbox.messages.whose(...)`). | [S14] |
| 10 | `AEDeterminePermissionToAutomateTarget` checks the Automation permission without a prompt: `errAEEventWouldRequireUserConsent` when never asked, `errAEEventNotPermitted` when refused, `procNotFound` when Mail is not running. | [S15] |
| 11 | Reading `~/Library/Mail` directly needs Full Disk Access, a grant to all protected data at once. This design does not use it. | [S16] |
| 12 | Contacts asks once (`requestAccess`, `NSContactsUsageDescription`) and finds a contact by email address. | [S17] [S18] [S19] |
| 13 | A daemon "whose UID is set to that of the logged in console user is not equivalent to an application that has been launched by that user". A GUI launch agent runs in the user's Aqua session with all GUI services. | [S20] |
| 14 | A command-line tool carries its usage descriptions in an Info.plist linked into `__TEXT,__info_plist`; without them the prompts do not appear. The prompt names the responsible process, so a tool started from Terminal asks as Terminal. | [S21] [S22] |

## The shape

```
 resident (ea-bot)          owner, LaunchDaemon                 owner, login session (Aqua)
 ─────────────────          ───────────────────                 ───────────────────────────
 graph_actions.py           ea-mail-mediator                    Tacitus.app, serve
   search-mail ...  ─────►   SAFE / GATED check (unchanged)      (launch agent)
   (unchanged call)          runs graph_actions.py as owner        ├─ EventKit, Contacts in process
   ~/.ea/state/mail-queue    backend macos:                        └─ osascript -l JavaScript mail.js
                             native_accounts.NativeMailClient          └─ Mail.app (Apple events)
                               ─► ~/.ea-private/native-queue ─►
                                  req-<id>.json / resp-<id>.json
```

- **The resident's calls do not change.** It runs
  `graph_actions.py search-mail ...` as today. The mediator classifies the
  verb from `mail_mediation.SAFE` and `GATED` as today. The owner-side
  child picks its client from `mail.backend` and `calendar.backend`.
  `native_accounts.NATIVE_VERBS` maps each verb to a client method, and
  `verb_class()` reads its class from `mail_mediation`, so the native
  backend cannot reclassify a verb (a test checks it).
- **Why a launch agent.** EventKit, Contacts and Apple events to Mail need
  the owner's login session, and the permission prompts need a screen.
  The mediator is a LaunchDaemon in the system domain, which has neither
  [S20]. So the helper runs as the owner's own launch agent
  (`~/Library/LaunchAgents/org.ea-system.tacitus-native.plist`,
  `LimitLoadToSessionType` Aqua), and the mediator reaches it through
  request files in an owner-private directory. Both ends are the owner;
  no trust boundary is crossed there.
- **Why the agent's program is the app itself.** macOS ties each grant to
  the responsible process [S22]. The agent starts the program inside
  Tacitus.app directly, so the grants name Tacitus. Started through Python
  or a terminal, they would name Python or Terminal, and every script of
  the owner would share them. `mail.js` runs as the helper's child, so the
  Automation grant is Tacitus's too (to verify on a Mac).
- **Swift where Apple has an API, JXA where it has not.** EventKit and
  Contacts are Swift frameworks. Mail has none [S13], so a fixed JXA
  script drives its scripting dictionary. The request is JSON on stdin;
  no script source is ever built from a request or from mail, and no verb
  runs a shell (a test checks the script for `doShellScript`, `eval` and
  `Function`).

### The protocol

Each request and each answer is one JSON object
(`native_accounts.make_request`, `parse_response`):

```json
{"v": 1, "id": "<32 hex>", "verb": "list-events",
 "args": {"calendars": ["<EventKit id>"], "start": "2026-10-27T00:00:00Z", "end": "2026-10-28T00:00:00Z"}}

{"v": 1, "id": "<same>", "ok": true,  "result": {"events": [...]}}
{"v": 1, "id": "<same>", "ok": false, "error": {"code": "permission-denied", "message": "calendar access is denied"}}
```

Error codes: `bad-request`, `unknown-verb`, `permission-denied`,
`not-determined`, `not-found`, `unsupported`, `mail-not-running`,
`out-of-scope`, `timeout`, `internal`, `protocol`. An answer that
targets a different id, a different version, or exceeds 16 MB is a
`protocol` fault. The first gated verb adds two codes, here and in
`native_accounts.ERROR_CODES`: `changed` and `already-sent` ("The helper").

**A mailbox that was not read is an error, never an empty list.** `mail.js`
reads the ids and the dates of a mailbox in one Apple event each. When one of
them fails, the whole request fails. Mail that gives no answer in time (Apple
event error -1712) is `timeout`, and an event that macOS refuses (-1743) is
`permission-denied`. When the two lists differ in length, the mailbox changed
between the events: both are read once more, and a second difference is
`internal`. An empty mailbox answers an empty list. A request that names no
mailbox is `bad-request`, and a scope without an account is `out-of-scope`.

The same holds for one message. When Mail does not answer for its
Message-ID, sender, recipients, subject, dates or headers, the request fails:
a blank there would take the message out of its thread. A message that has
left its mailbox since it was listed is skipped. When every message found is
gone, the answer is `internal`. A flag, an attachment name or a text that
Mail does not give is blank.

`list-messages` takes a `detail`. `full` is the whole record, read message by
message. `ids` uses only reads of the whole mailbox at once, so a large one
fits: `account`, `mailbox`, `local_id`, `message_id`, `date_received`, `read`
and `flagged`, and no sender, subject, recipient, header or text. Any other
value is `bad-request`.

`get-message` reads every mailbox it is given. `message` is null when none of
them holds the message, and a mailbox that Mail does not have is `not-found`.
The client asks for the inbox, sent, drafts and archive mailboxes first. When
none holds the message, it asks for the deleted mail and for the other
mailboxes in `search`. It raises `not-found` with `detail["absent"]` only when
every one of them was read. Nothing may take a message for gone without it.

The transport adds `"wait"` to the request: the seconds its sender waits,
counted from the moment the file is placed. The helper does not work past
it. A request without one counts as 60 seconds, for Mail 110. A command
that asks more than once has 110 seconds for all its requests, and each
names what is left ("The helper").

| Helper verb | Where | Class |
|---|---|---|
| `status`, `request-access` | Swift | read, setup |
| `list-calendars`, `list-events`, `get-event` | Swift (EventKit) | read |
| `create-event`, `update-event`, `delete-event` | Swift (EventKit) | **gated** |
| `find-contacts` | Swift (Contacts) | read |
| `mail-status`, `list-mailboxes`, `list-messages`, `search-messages`, `get-message`, `find-thread` | mail.js | read |
| `save-draft`, `delete-draft` | mail.js | draft |
| `move-message`, `set-flags` | mail.js | inbox state |
| `send-message` | mail.js | **gated** |

Tacitus.app serves the read and setup rows. It answers every other verb of
this table with `permission-denied`, "this version of the helper only
reads", before it reads an argument ("The helper"). The Python clients keep
the whole table, and `FakeNativeHelper(read_only=True)` answers as the app
does.

`NativeHelper.call` refuses a gated verb unless the call carries an
approval that the client method owning the gate minted for that
specific verb. An approval works only once. A code path that reaches
the helper without passing `send_draft`'s or `create_event`'s checks
sends nothing.

Two transports are available. `QueueTransport` is used by the services. A
request file named `req-<id>.json` goes in. The agent renames the file to
claim it and writes `resp-<id>.json` through a temporary name. The queue
must be a real directory owned by the owner, with mode 0700, on both
sides. `SubprocessTransport` runs the app's program with `call`, one process
per request, for an owner shell. Its prompts would name Terminal.

### The trust model, checked

| Question | Answer |
|---|---|
| Can the resident read mail or calendars directly? | No. It holds no token, as today. The helper's queue is owner-only. Mail and the agent run in the owner's login session. Apple events from another user to the owner's Mail, and EventKit as ea-bot (its own empty store), are expected to fail; "First tests on a Mac" item 18 confirms it. |
| Can the resident send? | No. `send-draft` is GATED in the mediator (unchanged). Owner-side, `NativeMailClient.send_draft` makes graph_client's checks: a fingerprint, a valid one-time token bound to the draft and that fingerprint (`graph_client._validate_library_token`), the content unchanged, the draft's lock held, and not the resident's euid. Then Mail's copy of the draft is read again; an edit made in Mail after the card is a change, and the owner reviews it on a new card. |
| Can the resident widen what the EA sees? | No. The accounts, mailboxes and calendars come only from the owner-private scope file. A folder name outside it is refused (`out-of-scope`). |
| Can a request inject a script? | No. `mail.js` is a constant inside the signed program, so there is no script file to change. Requests are data on its stdin. |
| What is new? | The TCC grants belong to one app. Whatever runs as Tacitus reads the owner's mail, as whatever holds the Graph token does today. The app is in the owner's own Applications folder. An owner process that changes it changes its code hash, and macOS then asks for the permissions again. An owner process can write the queue; owner processes already hold the tokens today. |

## The scope file

The scope file is `~/.ea-private/native-accounts.json` (owner, 0600).
Setup writes it from the accounts of this Mac's Mail that a person picks.
Each gets the usual mailbox names of its kind, and the calendars of that
account that the person can write to, which count as busy time and are never
written. A read-only calendar (a colleague's, holidays, a subscription) is
left out. With an Outlook account picked beside it, the calendar is Outlook's
and the file gets none of the Mac's. When the app gives no answer, the file
names no calendar, and one command adds them:

```bash
python3 preprocessor/native_accounts.py fill-scope
```

It asks for the permissions, then adds what is missing for the accounts in
the file. Neither setup nor this command removes what is there: a mailbox, a
setting or a calendar written by hand stays, and an account that has a
calendar in the file gets no other. Setup adds calendars only for an account
that is new in the file, or when the file names no calendar at all; the
command adds them for each account that has none. A file that cannot be read
is left as it is.

Mail finds an account by its name. An account is therefore left out, with the
reason on the screen, when it has no address, when another account in Mail has
the same name (one that is turned off counts too), or when the file has that
name for another address. The name is the one thing that changes in the file:
an account that was renamed in Mail, found by its address, gets its new name
there. When no picked account can be read, the setup page stays on the
question, and where the mail is read does not change.

An account that a later run of setup does not pick stays in the file and is
still read; setup says so. To stop that, delete its entry in `mail.accounts`,
and its calendars in `calendar.calendars`.

To write it by hand, start from
`deploy/macos/tacitus-native/native-accounts.example.json` and what the Mac
has:

```bash
python3 preprocessor/native_accounts.py accounts    # Mail accounts and their mailboxes
python3 preprocessor/native_accounts.py calendars   # every calendar EventKit sees, with ids
```

- `mail.accounts[]`: `name` (the account name as Mail shows it), `kind`
  (`exchange`, `gmail`, `icloud`, `imap`: the default mailbox names),
  `addresses` (the owner's own addresses; replies leave them out),
  `mailboxes` (the role names `inbox`, `sentitems`, `archive`, `drafts`,
  `deleteditems` when the defaults are wrong), `search` (the mailboxes a
  search reads; a message is looked for there too). A name that Mail does
  not have fails the doctor's row for the account. `search_days` sets the time window of a search and of
  the first read of a thread; `search_body` lets a search read message bodies (slow on a
  large mailbox).
- `calendar.calendars[]`: `id` (EventKit's identifier), `title`,
  `blocking` (a family calendar is context, not busy time), `write`.
  `default` is the calendar where an event goes; `ea_managed` is the EA's
  own rule calendar (the un-gated carve-out, as on Google). `shared` maps
  a colleague's address to a calendar of theirs that the owner sees in
  Calendar (a delegate or shared calendar): free/busy for that person then
  comes from the Mac.
- `contacts.enabled`: the Contacts framework answers `resolve-contact`.

## Read the calendars on this Mac

Tacitus reads the calendars that Calendar shows on this Mac. It cannot add,
move or delete an event there. The mail is a choice of its own ("Read the
mail on this Mac"). Setup does not offer this yet, so it is turned on by hand, as the owner, in this order:

1. Put the app on the Mac: `python3 scripts/native_app.py install`.
2. Open Mail, then run `python3 preprocessor/native_accounts.py
   request-access` and answer at the Mac's screen. It asks for Calendars,
   Contacts and Mail; only Calendars is needed.
3. List the calendars: `python3 preprocessor/native_accounts.py calendars`.
4. Write `~/.ea-private/native-accounts.json` (mode 0600) with the
   calendars Tacitus may read. No `mail` part is needed:

   ```json
   {"calendar": {"calendars": [
      {"id": "<id>", "title": "Work"},
      {"id": "<id>", "title": "Family", "blocking": false}]}}
   ```

   A calendar with `"blocking": false` is shown and never takes your time.
   A calendar the Google part of Tacitus reads already stays out of the
   list, or its events count twice. A calendar with the EA's own rules is
   named as `ea_managed` too ("The scope file"); its rules count only when
   no Google account holds an EA-Managed calendar.
5. Choose it. Name the mail you have, with its account when it is Gmail:
   `python3 preprocessor/accounts.py set --mail graph --calendar macos`, or
   `... set --mail gmail --mail-account <address> --calendar macos`. This is
   the owner's copy, which the assistant cannot change.
6. Write the same in `~/.ea/config/ea-config.json`: `"calendar":
   {"backend": "macos"}`. With no Microsoft sign-in, also
   `"availability": {"provider": "none"}` ("Other people's free/busy").
7. Restart the services ([macos-services.md](macos-services.md), "Restart by
   hand"), then run `python3 scripts/ea-doctor.py`. The rows
   `calendar backend` and `native accounts: ...` say what is missing.

**What changes.** The briefing, the times offered, the check of a draft's
times, the lookup of meetings with someone and the closure check read the
Mac. Google accounts in `scheduling-preferences.json` are read beside it as
before, and an event can still be added to one of those.

**When the Mac's calendars cannot be read** (the app is not there, a
permission is not given, a chosen calendar is gone, no answer in time), the
read fails. All the chosen calendars are read or none is. The solver gives
one plain sentence and no time, the briefing goes on and says so, Home shows
that sentence where today's calendar is, and the status light has a
condition for it. An unread calendar never counts as an
empty one.

**When a change is asked for,** the answer is one plain sentence: make it in
the Calendar app. No button, hold or invitation is offered for the main
calendar.

**A meeting you declined** in Calendar takes none of your time. An all-day
trip or conference still blocks its days, as it does on Outlook.

**Times.** A timed event is an instant in UTC, so a change to or from
daylight saving time moves nothing. An all-day event keeps its dates in
every zone. Each occurrence of a repeating event is an event of its own,
with an id of its own, and the EA-Managed mirror gets each on its own.

**To go back,** run step 5 with `--calendar graph` or `--calendar google`,
and write the same in `ea-config.json`. Setup run again keeps the Mac's
calendars, whatever mail account is picked there, and says so. With the mail
read from this Mac as well, an account picked there takes both.

## Read the mail on this Mac

Tacitus reads the mail that Mail shows on this Mac. It cannot write, send,
move or mark mail there. Setup does not offer this yet, so it is turned on by
hand, as the owner, in this order:

1. Do steps 1 and 2 of "Read the calendars on this Mac". Mail's permission
   is the one this needs. Leave Mail open: it is read through the program.
2. List the accounts: `python3 preprocessor/native_accounts.py accounts`.
3. Name the accounts Tacitus may read in `~/.ea-private/native-accounts.json`
   (mode 0600), beside the calendars when they are there:

   ```json
   {"mail": {"accounts": [
      {"name": "Work", "kind": "exchange",
       "addresses": ["you@example.edu"]}]}}
   ```

   `addresses` are your own addresses on that account. "The scope file" has
   the other keys. With no account named, no mail is read, and the doctor
   says so.
4. Choose it, with the calendar you have: `python3 preprocessor/accounts.py
   set --mail macos --calendar macos`, or `--calendar graph` or `--calendar
   google` with the account they need. This is the owner's copy, which the
   assistant cannot change.
5. Write the same in `~/.ea/config/ea-config.json`: `"mail": {"backend":
   "macos"}`.
6. Restart the services ([macos-services.md](macos-services.md), "Restart by
   hand"), then run `python3 scripts/ea-doctor.py`. The rows `mail backend`
   and `native accounts: ...` say what is missing.

**What works.** The briefing, a search, the list of a folder, one message, a
whole thread and the names of a message's files. The output has the shape it
has on Outlook.

**What does not.** A draft, a send, a move, a category, a snooze and a file's
content. Each such command answers with one plain sentence, "Do it in Mail.",
before an approval is used, and changes nothing. The list in
`preprocessor/mail_routes.py` (`ON_MAC`) names the commands that work; one
that is not on it is refused.

**What waits, and what asks.** A send you approved on Outlook stays queued
and says so once; it goes out if you go back to Outlook. An email that came
back from a snooze date on Outlook stays where it is. Your own reply, in the
Sent mailbox of any account you named, closes the work it answers. Mail does
not show Tacitus who really sent a message. So an acknowledgement in this
mail, such as "we have your submission", asks you first.

**The Outlook mailbox is never read instead.** A Microsoft sign-in can stay
for the calendar or for free/busy. `graph_client` then refuses every request
that is not for one of those, so a command that has no answer on the Mac
fails and says why.

**Mail kept from hosted models stays kept.** The commands run in the owner's
mediator, which reads the owner's copy of the choice and applies the same
rules as on Outlook, whatever `ea-config.json` says.

**To go back,** run step 4 with `--mail graph` or `--mail gmail --mail-account
<address>`, and write the same in `ea-config.json`; or run setup again and
pick Outlook or Gmail, which takes the calendar too and says so. While setup
does not offer the Mac, Enter at its accounts question does the same. The
scope file stays and is not used. A row that came from Mail
keeps the id it has there, so its thread is not found on the other account.

## Identities

| Graph | Native | Note |
|---|---|---|
| message `id` (changes on every folder move) | `nm_` + base64url of the RFC 5322 Message-ID | Stable across moves, so `ledger_sync`'s id healing never fires. The same Message-ID in two mailboxes (Gmail's INBOX and All Mail) is one message when sender, sent date and subject agree; the inbox copy wins. When they do not agree, `get-message` says `ambiguous` and the client raises `not-found` with `detail["ambiguous"]`: neither message is taken. |
| `conversationId` | `nt_` + base64url of the thread's root Message-ID: the first id in References, else In-Reply-To, else the message's own | A reply that carries neither header starts its own thread. A thread read finds every message whose headers name the root (`find-thread`), then keeps those whose own root it is. |
| draft id | `nd_` + a random hex id, in the owner-private draft registry | Mail keeps no editable draft. An edit saves a new Mail draft and deletes the old one; the handle and the approval fingerprint stay with the registry. |
| event id | `ne_` + base64url of the EventKit identifier and, for an occurrence, its date | Every occurrence shares the identifier [S11]. |
| folder | a role (`inbox`, `sentitems`, ...) mapped per account | `parentFolderId` is the role, one id for every account in the scope, so mail in two inboxes compares equal to one inbox id. For a mailbox without a role it is `<account>/<mailbox>`. `get_folder` gives the same ids. |
| `sent_copy` | on mail in a Sent mailbox: true when From is an address of the scope | A copy in any other mailbox never carries it, whatever its headers say. When one message id is in Sent and elsewhere, a thread shows the owner's sent copy. |
| categories | none | Mail has no categories (see the table below). |

Every handle is a plain mail id (`mail_mediation.is_plain_id`), so the
mediator's id checks apply unchanged. A message with no Message-ID, or with
one longer than about 380 bytes, has no handle. It is left out of every read,
and one line on stderr gives the count, without a subject or an address.
Such messages are rare. An id that long in References names no thread.

## Verb mapping

Status values: **built** (implemented in the prototype and tested with
the fake), **design** (specified here, not yet built), **partial**,
**gap** (no native equivalent exists).

| graph_actions verb | Class | Native operation | Status |
|---|---|---|---|
| `search-mail` | SAFE | `search-messages`: subject and sender, the body within `search_days`, over the scope's mailboxes | built, wired; a scan in Mail, not a server index, so slower |
| `list-mail` | SAFE | `list-messages`, newest first, ids and dates in one Apple event per mailbox | built, wired |
| `get-message` | SAFE | `get-message` by Message-ID in role order, then the other mailboxes of the scope | built, wired |
| `get-conversation` | SAFE | `find-thread` on the root Message-ID, then the root filter | built, wired |
| `create-draft` | SAFE | `save-draft` (new outgoing message, saved to the account's Drafts) | built (Mail behaviour to verify) |
| `create-reply` | SAFE | `save-draft` with Mail's `reply` command (threading headers), recipients set by the EA (reply-all minus the owner) | built (Mail behaviour to verify) |
| `update-draft` | SAFE | new Mail draft, old one deleted, handle kept | built |
| `delete-draft` | SAFE | `delete-draft` in the account's Drafts only | built |
| `preflight-check`, `draft-snapshot` | SAFE / bot | the registry entry is the draft's content | design (port `graph_client.preflight_check`'s rules) |
| `attach-file`, `remove-attachment` | SAFE | the registry's attachment list, then a re-save | design (Mail's attachment element to verify) |
| `get-attachments` | SAFE | the files a `get-message` record names: name, type and size | built, wired; the id is the file's place in the message |
| `download-attachment` (`scan-attachments` runs as the resident through these two) | SAFE | Mail's `mail attachment` element and `save` | design; the verb answers that the file opens in Mail |
| `archive-message` | SAFE | `move-message` to the account's archive mailbox | built |
| `archive-conversation` | SAFE | one move per message of the thread | design |
| `mark-read` | SAFE | `set-flags` | helper built, client design |
| `set-categories` | SAFE | none on the server | **gap**: Mail has no categories. Options: Mail's seven flag colours, or EA labels in the owner-private store, visible only to Tacitus. The tagger's categories become local. Until then `set_categories`, `ensure_folder` and `move_message` raise `MacMailReadOnly`. |
| `snooze-message`, `wake-snoozed` | SAFE | Mail flag, move to archive, the same `snoozed-messages.json` | emulated: Mail flags carry no due date |
| `create-todo` | SAFE | EventKit reminders (a fourth prompt) | design, optional |
| `resolve-contact` | SAFE | Contacts framework (`native_accounts.resolve_contact`) | partial: the People API's ranking by recent contact is lost |
| `calendar-view` | SAFE | `list-events`, Graph's calendarView shape | built, wired |
| `get-event` | SAFE | `get-event` | built, wired |
| `clear-hold` | SAFE | `delete-event` on a hold: the `[EA Hold]` line in the notes stands in for the category | client built; the verb refuses until slice 10 |
| `send-draft` | GATED | `send-message` after the gate | built (Mail behaviour to verify) |
| `schedule-send` | GATED | the helper's own record ("The helper") | design; the agent must be running at send time |
| `create-event` | GATED | `create-event`, attendee-less | client built, the verb refuses until slice 10; **with attendees: gap** [S6] [S7]. Experiment: Calendar.app scripting [S9]. Until then the answer is `unsupported`, and the owner sends the invitation from Calendar or Outlook. |
| `update-event`, `delete-event` | GATED | EventKit `save`, `remove` | design, the verbs refuse until slice 10; whether the server notifies attendees when the organizer moves or deletes a meeting through EventKit is to verify |
| free/busy (getSchedule) | SAFE (solver) | the availability provider | see "Other people's free/busy" |
| mailbox settings, working hours | read | none | gap; the EA-Managed `wh` tokens are already the solver's source |
| Teams DMs plugin, Outlook-category tagger | owner | none | Graph-only |

`gmail_client.py` and `google_calendar_client.py` remain in use for a
`gmail` or `google` backend. On `macos`, a Gmail account in Mail is
read like any other account. The EA-Managed calendar is whichever
calendar the scope names.

### The reads of the scheduled jobs

`NativeMailClient` meets `accounts.MAIL_CONTRACT` and `READER_CONTRACT`.
Mail has no server that answers these reads, so each is made of the four mail
reads of the helper:

| Contract reads | Made of |
|---|---|
| `get_messages`, `get_sent_full`, `list_folder_ids`, `get_list_mail` | one `list-messages` per account. The start of the text costs a read of each message, so only a read with a window has a `bodyPreview`. |
| `get_entire_inbox` | the inbox of the search window with previews, then the whole inbox without |
| `get_message_fields` for the folder and the read state | an `ids` listing of each mailbox, kept for 60 seconds and shared by every row that asks. The first mailbox that holds the Message-ID answers, in the order above. "None holds it" is said only from listings made in one pass, so a message that moved after an earlier listing is not taken for gone. |
| `get_message_fields` for other fields, `find_rfc_message` | `get-message` |
| the conversation reads | `find-thread`, over the inbox, sent, drafts and archive mailboxes for a thread that is shown, over every mailbox for a thread's fields. It covers the scope's `search_days`, and mail of any age when the thread's root message is not in that window (item 12 of the First tests measures the cost). |
| `get_flagged`, `get_sent_page` | an `ids` listing, then `get-message` for each message on it. Messages that share a Message-ID (mail that came direct and through a list) are read with `find-thread`, each one. Many flagged messages take long and can end in a timeout. |
| `list_messages_from` | `search-messages`, then an exact match of the address, and a larger search when other mail took the place |
| `conversation_to_check` | `find-thread` over every mailbox of the scope, for mail of any age: the thread as the keep rules read it |

- A 404 (`gmail_backend.NotFound`) says that every mailbox of the scope was
  read and none holds the message. A mailbox that does not answer raises, and
  the failure is kept for the same 60 seconds.
- Each read has one time limit, however many requests it makes. A read that
  runs out of time raises; it never returns the part it has. One read may:
  `get_conversation_messages`, which shows a thread, gives what it read and
  says that the thread is truncated.
- `lastModifiedDateTime` is left out, since Mail keeps none, and
  `get_inbox_index` raises `unsupported`, since a bulk listing names no
  thread. `ledger_sync` then asks row by row.
- The client has `read_only` set. The tagger, the admissions filter and the
  list digest skip the step that would sort or move mail, and say so in one
  line of their log.
- `failure_line` says in plain words why the mail was not read. It ends by
  saying that nothing is known to be missing or answered.

## What the closure scrubber and ledger_sync read

| Signal | Graph input today | Native input | Difference |
|---|---|---|---|
| `user_replied_outlook` | Sent Items (14 days) by `conversationId`; Archive as a second sent source (`_split_archive`) | each account's Sent mailbox, joined on the thread root | Same logic. A message counts as the owner's only as the copy in a Sent mailbox from an address the scope file names (`sent_copy`), in a thread that is read as well (`_by_the_user`); a message in any other mailbox does not. Sent mail from the phone appears after Mail syncs. |
| `user_replied_gmail` | Gmail `threadId` | the same thread root | Folds into the first signal: Gmail accounts in Mail join on References. |
| `inbound_ack`, `confirmation_email`, `project_member_completion` | inbox (14 days) | inbox mailboxes | Same fields. An acknowledgement (`inbound_ack`) proposes here and never closes a row (`closure.on_macs_mail`): the sender, the thread and the trace headers are text in the message, and Mail gives no verdict on them. |
| `calendar_event_match` | calendarView (30 days) | EventKit | Same shape. |
| `meeting_response_sent` | "Accepted:" subjects in Sent | the same subjects in a Sent mailbox | Calendar answers an Exchange invite through the server and a Google invite through Google, so an answer given there may never be in Sent, and its row stays open. EventKit has the owner's own participant status, but the app's event record has no time of change, so nothing says when he answered and no record is made from it. |
| `ledger_sync` in inbox / archived | `parentFolderId` against the inbox id; re-resolve by `conversationId` on a 404 | the 60-second listing of each mailbox: in the inbox, elsewhere, not found or not read (both UNKNOWN); an id that two messages carry is in the inbox while one of them is | Message-IDs do not change on a move, so a message that no mailbox of the scope holds is UNKNOWN: the thread is not asked for another one, and the row keeps its id and stays open. A reply followed by an archive (`replied_and_archived`) counts only when the sent copy went to the row's sender; else the archive proposes. `ea_moves` records the native client's moves the same way (wiring step). |

## Permissions and first run

The system shows three prompts. Each prompt appears once. Each prompt
names Tacitus (to verify at a Mac's screen):

1. **Calendars** (full access), from `requestFullAccessToEvents`.
2. **Contacts**, when the scope enables it.
3. **Automation of Mail**, from `AEDeterminePermissionToAutomateTarget`
   with a prompt. Mail must be open, or the answer is `procNotFound`.

```bash
python3 preprocessor/native_accounts.py request-access      # the three prompts, through the agent
python3 scripts/ea-doctor.py                                # the rows below
```

The doctor (`check_native_accounts`, `native_accounts.doctor_rows`) asks
the agent, so it reports the agent's grants, not the shell's:

| Row | PASS | WARN | FAIL |
|---|---|---|---|
| `native accounts (macOS)` | no backend is macos | | macos set on another OS |
| `native accounts: scope` | | | the scope file is missing or unreadable |
| `native accounts: helper` | the agent answers | | no answer: the app is not there, or nobody is logged in |
| `native accounts: availability provider` | graph or owa | none | |
| `native accounts: outlook-web-auth token` (owa) | the plugin holds a token | no token now | |
| `native accounts: <calendar, mail, contacts> permission` | authorized | not asked yet; Mail not running | denied (fix: the Privacy & Security pane) |
| `native accounts: Mail account <name>` | its role mailboxes exist | | not in Mail, or a mailbox is missing |
| `native accounts: Mail accounts` | | | the scope names no account: no mail is read |
| `native accounts: calendars` | every scope calendar exists, and one is the owner's own | the helper did not list them | one is gone, or none is the owner's own: no calendar is read |

`calendar backend` and `mail backend` pass for `macos` (`check_backends`,
`accounts.doctor_rows`). The doctor checks the Microsoft sign-in when mail, the calendar or other people's
free/busy comes from Graph.

The app is signed ad hoc, so macOS ties a grant to its code hash. An app
with changed code is expected to ask again (to verify). The same app, byte
for byte, is expected to keep its grants, so an update that leaves the
helper alone leaves the app alone.

## Other people's free/busy

The solver asks one question of other calendars:
`scheduling_engine._schedule_detail`, getSchedule's availability view per
address. It feeds `_get_internal_busy_slots` (Step 3 of
`_build_candidate_slots`, for `propose-meeting` and `reschedule-brief`) and
`check-attendees`. Nothing on a Mac answers this for a colleague [S8], so it has
its own seam, `availability.provider` (`preprocessor/availability.py`), now
wired into `_schedule_detail`:

| Provider | Reads | Needs | Notes |
|---|---|---|---|
| `graph` | Graph getSchedule (least privilege `Calendars.ReadBasic`; not for personal Microsoft accounts) [S23] | an app registration (SETUP.md Option A or B) or the institution's admin-consented app | today's behaviour, the default |
| `owa` | the same call on the token the [outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth) owner plugin harvests from the owner's Outlook on the web session (SETUP.md "Option C: no registration (outlook-web-auth)") | that plugin, its first sign-in and its cron | no registration. The provider checks the plugin holds a token first and says so when it has not. `graph_client` asks plugin token sources after its own cache, so on a Mac with no registration this is the plugin's token. The plugin's README says the Outlook REST audience works for everything except flagged-message detection. |
| `none` | nobody | nothing | the degraded mode below |

**Under every provider, the Mac first.** With `calendar.backend` `macos`,
an address that the scope maps to a calendar the owner sees (the owner's
own calendar, or a shared calendar) answers from EventKit
(`availability.LocalFirst`).

**The degraded mode (`none`).** Specified at the one consumer and built:

- `_schedule_detail` answers every address with an empty view and
  `NONE_REASON`; Graph is never called.
- `_get_internal_busy_slots` then marks each internal attendee
  `unchecked` and adds no busy time for them, as for any unreadable
  calendar. The options fit the owner's calendars, the EA-Managed tokens,
  and what the thread states.
- What the thread states still binds. Offered times (an attendee's
  `availability`), a booking link's slots (`availability_complete`),
  `excluded_days` and a stated timezone (Step 4) apply unchanged, so
  `none` loses nothing when the other side named times.
- The output says so: `"availability": {"provider": "none", "mode":
  "invitee-picks"}` on `propose-meeting` and `check-attendees`, each
  internal attendee `NOT CHECKED: ...` in `attendees_checked`, and one
  warning: "offer them and let <people> pick, or ask for a booking link"
  in place of "could not read the calendar".
- The reply offers two or three times (the operating file's rule for a
  yes to a meeting) and asks the invitee to pick or to send a booking
  link. An EA hold on each offered slot keeps it free until the answer
  (the existing hold path); `validate-draft` re-checks the owner's side
  when the answer comes.

**Generalising `owa` beyond one tenant.** The plugin is per user, not per
institution in its code; it signs in to whichever tenant the owner uses.
What a second tenant, or another institution, needs:

1. **One profile and token per account.** The harvest keeps one browser
   profile and one token file. An owner in two tenants needs one of each
   per account, an auth source that takes the account, and a provider that
   asks the tenant that holds the attendee (free/busy works within a
   tenant, and across organizations only where they federate it).
2. **Federated sign-in pages.** The headless run notices an expired
   session by the Microsoft sign-in hosts. A tenant that federates to its
   own identity provider sends the browser elsewhere, so the test should
   be "not on the Outlook host". The plugin's network grant names two
   hosts; such a tenant adds its identity provider's host, which the owner
   consents to on install.
3. **Other clouds.** Government and national clouds use other Outlook,
   sign-in and Graph hosts; they become settings.
4. **Tenant policy.** Conditional access (a compliant device, token
   binding) can refuse a headless browser, and continuous access
   evaluation shortens tokens. The plugin then cannot work there, and the
   README's rule stands: only where the organization's rules allow it.
5. **The token cache's format** in the browser is Microsoft's and can
   change; that risk is the same for every tenant.

## The long-term path: one Tacitus app per provider

Per-user registration is the most demanding step in the install on every
platform. It requires an IT request for an Azure app, or a Google Cloud
project, for each user. The lasting fix is for the Tacitus project to
register once so that every install uses that registration.
[published-oauth-apps.md](published-oauth-apps.md) is the design. The code
is in place with the ids empty:

- **Microsoft.** The project publishes one multitenant Entra app
  ("Accounts in any organizational directory") as a **public client**. A
  public client runs on the user's machine and holds no secret ("they
  can't have client secrets") [S24]. Sign-in uses the authorization-code
  flow with PKCE on a loopback redirect, or the device-code flow. Each
  institution's administrator consents once for the whole tenant
  (`prompt=consent`, or the admin consent URL). After that, no user of
  that tenant is asked [S25]. The client id ships in the code
  (`PUBLISHED_GRAPH_CLIENT_ID` in `preprocessor/published_apps.py`). It
  applies when `GRAPH_CLIENT_ID` is empty. Tokens stay in the
  owner-private MSAL cache on the user's machine. The project holds no
  token and runs no server.
- **Google.** The project publishes one OAuth client of the desktop type.
  This is a public client with PKCE and a loopback redirect [S26]. Gmail
  scopes are restricted. The project passes Google's verification and an
  annual security assessment once, for every user [S27]. Calendar-only use
  needs the lighter sensitive-scope review.
- **On every platform.** SETUP.md Option D is that sign-in. Options A and
  B stay for an install with a registration of its own. The Google Cloud
  steps disappear. Linux, macOS and Docker installs use the same two
  client ids. Option C (outlook-web-auth) stays for a tenant whose
  administrator will not consent.
- **Beside the native backend.** The two compose. A Mac keeps mail and
  calendars native and asks the Tacitus app only for free/busy
  (`availability.provider` `graph` on the project's client id). This needs
  the smallest consent: `Calendars.ReadBasic` [S23]. An administrator who
  would not consent to mail access may consent to that. A Linux install
  uses the app for everything.
- **What the project takes on.** The project owns the registrations, the
  Google verification and its renewal, and answers administrators' consent
  questions. Consent can be revoked per tenant at any time [S25].

## Limits

- Mail must be running, signed in and synced, and the owner must be logged
  in, because the agent runs inside the login session. After an unplanned
  reboot with FileVault, nothing runs until the owner unlocks the disk
  (docs/macos-services.md).
- Speed: Mail answers `whose` clauses by scanning messages. A search, a
  thread read and a bulk list each cost seconds on a large mailbox. These
  costs have not been measured yet. A slow Mail read holds the other Mail
  reads, not the calendars ("Mail has its own thread").
- There are no server-side categories. Snooze is a flag, a move and the
  local file.
- Sent-mail signals come from each account's sent mailbox after Mail syncs
  it. A meeting answer may not appear in Sent at all (see the scrubber
  table).
- Bodies are plain text. Mail scripting writes text, so HTML formatting in
  a reply is Mail's own behavior.
- There are no invitations through EventKit [S6] [S7]. There is no
  colleague's free/busy data without a provider [S8].
- A changed helper is expected to need new grants.

## Data sovereignty

On this backend, mail and calendars never touch a token or a server that
Tacitus holds. They move between Mail, Calendar and the helper on the
Mac. What reaches a model is decided by the existing lanes. A local model
on Apple silicon serves the existing `local` tier. This is an
OpenAI-compatible server on the Mac behind https. The remote layer
refuses http, so a TLS proxy such as `tailscale serve` or Caddy fronts
it. Set it up with `remote_llm.py init`. A 27B model at 4-bit
quantization is about 15 GB of weights. Use a Mac with 32 GB or more of
unified memory. [model-routing.md](model-routing.md) describes which
lanes can be local, and the per-task routing table with its stakes and
keep floors.

## Owner steps

1. `python3 /opt/ea-system/scripts/native_app.py install`: the ready-built
   app, checked and started ("The app on a Mac"). It needs no compiler.
   In a release with no record of the app it says so and does nothing. A
   developer can make an app by hand ("First tests on a Mac", step 1).
2. Copy the example scope file to `~/.ea-private/native-accounts.json`
   and fill it from `native_accounts.py accounts` and `calendars`.
3. `python3 preprocessor/native_accounts.py request-access`: three
   prompts.
4. For `owa`: install outlook-web-auth (SETUP.md Option C, five steps).

Today's path on the same Mac: an IT request for an app registration and
its secret (Option A), or the plugin anyway (Option C), plus a Google
Cloud project with its consent screen and test users per Google account.

## Design for the native backend

**Nothing in this section is built unless a line says so.** The sections
above describe the prototype that exists; this one is the plan for the
product.

**The decision.** On a Mac, a new user connects at once through the
accounts already in Internet Accounts (Mail and Calendar, a work Exchange
account included), with no app registration from their IT. When a
registration is granted later, the install switches to the Microsoft Graph
backend and keeps its rows. The separate assistant account and the
mediator stay as they are. Mail's and Calendar's own permission systems
(the macOS prompts, the per-app switches in Internet Accounts) are one
more layer on top, never a replacement.

**One limit on that promise.** "No registration" helps only where the
institution lets the Mac's own Mail sign in at all. A tenant that refuses
an app registration can also refuse Mail (a conditional-access rule that
allows only its own mail app or a managed device). To verify before
slice 4: whether Mail's Exchange account type still depends on Exchange
Web Services, and what Microsoft's retirement plan for that service
means for it. The first line to read in a contributor's probe report is
M5: the account type Mail reports for the
work account, and whether its inbox reads.

### The row key

**Today.** A ledger row holds `source_message_id`, `conversation_id`
(Outlook) and `gmail_thread_id`. Closure signals 1 to 6 join on the last
two (`closure_scrubber.py`, its first lines). The id is the provider's:
Graph's `conversationId`, Gmail's `threadId`. Counted with `grep -rIlE
'conversation_id|conversationId' --include=*.py preprocessor botcore
scripts`:

| Where the id is used | Count | Files |
|---|---|---|
| Any mention | 109 files, 1,168 lines | |
| SQL that selects rows by it | 12 statements in 8 files | `ledger.py` (4), `cases.py` (2), `closure.py`, `preprocess.py`, `home_deeper.py`, `home_items.py`, `web_requests.py`, `ghost_backtest.py` |
| Tables with the column | 4 | `ledger`; `case_parts` (`cases.py`); `project_messages` (`project_store.py`, in its primary key); `mail` (`sent_index.py`) |
| A read from the server by it | 14 Graph filters (`conversationId eq`) in 6 files | `graph_client.py` (8), `graph_actions.py` (3), `closure_scrubber.py`, `project_dashboard.py`, `mail_tuning.py`, and the contract text in `accounts.py` |
| A join in memory (a message's `conversationId` against a row's) | 31 files | the scrubber's maps (`_sent_by_conversation` and the two beside it), `ledger_sync`, `preprocess`, `mail_privacy`, the chat's draft and send paths |
| State files keyed by it | | the web chat's thread per conversation (`item_threads.py`), the kept-mail records (`mail_privacy.py`), draft confirmations, scheduling thread state |
| `gmail_thread_id` | 9 files | the same joins for a Gmail account beside Outlook |

Every one of these compares the id as an opaque string. None parses it.

**A provider's conversation is not the References chain.** Exchange
groups by its own Thread-Index and the subject: a reply with a changed
subject starts a new conversation and keeps the same References chain,
and a client that drops References stays in the conversation. Gmail
splits a thread on a changed subject too. So a join on the RFC chain and
a join on the provider id disagree on some threads. Replacing the join
everywhere would change what closes on every Outlook install, which the
standing rule forbids (an existing install does not change behaviour).

**The proposal: the RFC ids are the row's identity, the provider id is
its cache, and the join sites do not change.**

1. **One opaque thread key per backend, in the existing column.** On
   `macos` the value is the `nt_` handle of the thread's root Message-ID
   (built: `native_accounts.conversation_handle`), so on a Mac the
   References chain is the join. On `graph` and `gmail` it stays the
   provider's id. None of the 109 files changes for this.
2. **The RFC ids are in one side table, `thread_keys`** (built): the
   source message's Message-ID, and the thread root (the first id in
   References, else In-Reply-To, else its own), beside the provider's own
   ids. No other table has a column for them. The other tables that hold
   a conversation id reach a line through what they hold already:

   | Table | The way to a line |
   |---|---|
   | `case_parts` | each part has a ledger row (`ledger_id`), and the row has the line; a part's own conversation id is the line's `thread_id` |
   | `project_messages` | its `conversation_id` is the `thread_id` of a line of the same conversation: the only id the nightly filing and the assistant's `file-message` give it. With no such line, its own message can be asked for only when it holds a message id, a sender and an exact time (all three are optional in `file-message`); a conversation handle alone decodes to the thread's root, not to the message |
   | the sent index | none: it is a cache, and a sync builds it again from Sent Items |

   What reaches no line this way (a part or a filed message whose
   conversation no line names) is not re-keyed, and is listed.
3. **One resolver** (`thread_keys.resolve`, built for Outlook and Gmail):
   from a line to the backend's message id and conversation id. Graph: a
   filter on `internetMessageId`. Gmail: an `rfc822msgid:` search.
   `macos`: the handles (not built). The switch uses it, and
   `ledger_sync` can use it as a second way to heal a stale message id.
4. **A fallback join only where the cache is empty.** A row that was just
   re-keyed and whose message the new backend has not found yet has RFC
   ids and no `conversation_id`. For such a row alone, the scrubber's maps
   also match on `rfc_root_id`. A row with a `conversation_id` joins as
   today.

**The sender writes both ids, so neither proves anything alone.** A
Message-ID and a References header are text in the mail, set by whoever
sent it. A mail can carry a Message-ID that another mail already has,
and a mail can name any thread's root in its References. Four rules keep
the RFC ids from being taken as proof of which message or which
conversation a row means. They are part of slice 1 and slice 6, not a
later hardening.

- *A handle resolves to one message or to none.* A line keeps, beside
  `rfc_message_id`, the account, the date the provider gave and the
  sender's address intake gave. The resolver answers a match only when
  exactly one message in that account has the Message-ID and its sender
  and date agree with the row. Two or more candidates are `ambiguous`:
  the resolver picks none, the row keeps its RFC ids, gets no
  `conversation_id`, and is listed for the person (the doctor counts
  them, and the switch's result names them). On `macos` the `nm_` handle
  resolves the same way, with Mail's own id for the message as the
  binding where Mail still has it.
- *"One message in two mailboxes" is decided by content, not by id.* Two
  copies count as one message (Gmail's Inbox and All Mail) only when
  their sender, date and size agree as well as their Message-ID, and
  the provider has them in one conversation (else there is no one
  conversation id to answer with).
  Otherwise they are two messages with one id, which is the ambiguous
  case above; no rule picks the inbox copy.
- *On a join by the root, only the owner's own Sent mail closes.* The
  root join (the `nt_` key on `macos`, and the empty-cache fallback on
  every backend) says only that a message names the same root. Evidence
  that closes a row there is a message in the Sent mailbox of one of the
  owner's accounts, from one of the owner's addresses. A received
  message on that join counts as the awaited reply only when its sender
  was on the thread before it: a sender or a recipient of the message
  the row was lodged from, or a recipient of the owner's own mail in the
  thread. Any other received message on the root proposes at most, and
  never closes.
- *A reply goes to the message the row was lodged from.* When a stale
  message id is healed through the thread, the new target is never a
  message whose sender was not on the thread already (the same test as
  above), and the recipients of the reply come from the row's own
  message. With no such message the reply fails with `not-found` and the
  row is reported; it never falls to the newest message under the root.

**Built: the record, and a measure. Nothing joins on it.** The ledger
database has a side table, `thread_keys`, with one line per row and
message the row was lodged from (`preprocessor/thread_keys.py`). The
ledger's own columns are as they were.

- *What a line holds.* What the provider said of the message: the
  provider, the account, the folder it was in, the provider's own message
  id and conversation id, the date. And what the sender wrote: the
  Message-ID, the root, and the References chain (its root and its newest
  ids). The sender's address on a line is the one intake gave with the
  message: the row's, or, for a row reopened on a newer message, that
  message's. The read never writes one.
- *A message kept on the machine.* The read is the owner's, and the table
  is one the assistant's account reads, so a line holds no more than a
  hosted lane may read of the message. The read decides the keep level
  from the message itself and its records. At "Kept on your machine" the
  line is `kept`: it holds the provider's conversation id and the date,
  and no Message-ID, no References, no folder and no sender. When the keep rules
  cannot be read, the run writes nothing.
- *How it is made.* A new row that names a message gets a `pending` line
  in the row's own write, with no mail read. Intake then reads each
  pending message once, by the provider's id, a few a run, on Outlook and
  on a Gmail install. The run has 20 seconds, and each read gets what is
  left of them as its deadline. When the provider is down, throttles or
  does not answer, the run ends and no line counts a try. A read that
  fails for the line's own reason leaves the line for the next run, three
  times at most, then `failed`. An id the provider does not know (a moved
  or deleted message, a row whose id is not a mail id) is `gone` after one
  read. A failure at either step never stops a row.
- *The rule a reader of a line keeps.* A Message-ID is a hint. It counts
  only together with the mailbox the message was found in and the
  provider's own id for it, both read from the provider by that id and
  never by a search for the Message-ID. When two messages of one account
  are recorded with one Message-ID, both lines are `ambiguous` and no
  rule picks one. The table is in the ledger database, which the
  assistant's account writes, so a reader that acts on a line reads the
  provider again and requires it to agree.
- *One message, two ids.* A message moved to another folder has a new
  provider id on Outlook. Two lines with one Message-ID are one message
  when the provider gave both the same conversation id and the same date;
  any other pair is two messages, and `ambiguous`.
- *Rows from before the table.* `backfill` notes and reads lines for open
  rows and rows closed in the last 30 days, 500 a run at most. A person
  runs it; no deploy step, timer or hook does. It reads mail, so the
  owner's account runs it (the assistant's account gets exit 2 and "run
  it as the owner"), from the install's code folder, with `EA_DIR` set to
  the install's data folder as the owner's timer line for `run-agent.sh`
  sets it:

  ```bash
  EA_DIR=<the install's data folder> .venv/bin/python3 preprocessor/thread_keys.py backfill --limit 50
  ```

  Run it again while `left` is above 0. `other_provider` counts pending
  lines of a mailbox this install's mail backend does not read (a second
  Gmail mailbox beside Outlook); no run here reads them. `--retry-failed`
  reads `failed` lines again.
- *The measure.* `thread_keys.py compare` reads the ledger and prints
  counts only: how many of the provider's threads a join on the root, and
  a join on the whole chain, would keep whole, split or merge, and how
  many rows are left out and why (pending, no Message-ID, kept,
  ambiguous). `thread_keys.py status` prints the lines by state; a state
  the module did not write prints as `other`. Either account runs these
  two. An owner process opens only the install's own ledger, so `compare
  --db <another file>` is for the assistant's account.

**Built: the resolver.** `thread_keys.resolve(client, line)` asks the mail
client for every message, in any folder, with the line's Message-ID
(`find_rfc_message`, in the readers' contract of `accounts.py`), and
answers one of four. It writes nothing and takes no id from the line: the
ids in an answer are the provider's.

| Answer | When |
|---|---|
| `same` | one message, under the ids the row holds |
| `moved` | one message, under another message id or conversation id; the answer has both |
| `not found` | no message; or one whose sender or date is not the line's |
| `ambiguous` | several messages that are not copies of one; or more than the read shows; or two messages recorded with one Message-ID |

- *What it does not ask about.* A line that `usable` refuses (pending,
  kept, gone, no Message-ID) and a line with no sender or no date get
  `not found` with the reason, and no read: there is nothing to agree
  with.
- *The sender is the line's.* A line noted with a person who did not send
  the message answers `not found`, reason "another sender": some "waiting
  on" rows. It is listed and not re-keyed.
- *An id with no angle brackets.* Outlook is asked for the id as the
  standard writes it, in brackets. A message whose own Message-ID has none
  answers `not found`, reason "no message", though it exists.
- *The size.* Gmail gives one with each message. Outlook gives none in a
  message; a second read asks for the size Exchange keeps, only when
  several messages answer. When the size is unknown the messages are not
  copies, so the answer is `ambiguous`.
- *An error is no answer.* When the provider is down or refuses, the
  error reaches the caller; it is never `not found`.

Not built: the resolver on `macos`, the fallback join, the corpus replay
of `shadow`, the switch. A row of a second Gmail mailbox beside Outlook
keeps a pending line: `fill` and `check` read the install's own mail
backend only.

The tests name both cases with made-up mail: a second message with the
row's Message-ID from another sender (the resolver answers `ambiguous`
on the fake Graph and the fake Gmail, and on the fake helper when that is
built; no draft and no re-key lands on it), and a stranger's message whose References names the
row's root (it closes nothing, it is not a reply target, and it does not
change the reply's recipients).

**Proving it changes nothing on Outlook, before a Mac user depends on
it.**

- *By construction.* Step 2 only writes the side table. A test greps
  the join sites: none reads the table except the resolver and the
  empty-cache fallback, and the fallback's guard is "no `conversation_id`",
  which no Outlook row from mail has.
- *Round trip, on the owner's mailbox, read-only.* `thread_keys.py
  check` (built): for every open row and every row closed in the last 30
  days, resolve its line and compare with the message and conversation
  ids the row holds. It prints counts only: the four answers with their
  reasons, `thread_changed`, and the rows it left out and why. "Same or
  moved" on every row whose message still exists is the proof that a
  re-key lands on the right thread.

  ```bash
  EA_DIR=<the install's data folder> .venv/bin/python3 preprocessor/thread_keys.py check --limit 200
  ```

  It reads mail, so the owner's account runs it, as `backfill`. It is
  bounded: 200 lines unless `--limit` says otherwise, 1,000 at most, one
  at a time, the newest rows first; `not_checked` counts the rest. A line
  costs one request on Outlook and a second one when several messages
  answer; on Gmail one search and one read for each message found, three
  at most. The client's own retries come on top, inside a limit of 30
  seconds a line and about 3 seconds a line for the run. At the first
  sign that the provider is down or throttles, the run ends and says so
  in `stopped`. It changes nothing in the mailbox or the ledger.
- *Shadow join, on the same data.* `thread_keys.py shadow --days 90`:
  for each row, the set of messages the provider id joins and the set the
  RFC root joins; counts of identical, split and merged threads, by cause
  (subject changed, no References, list mail); then the closure corpus
  (`scripts/build_closure_corpus.py`, `closure_harness.py`) replayed
  under each join, with the number of rows whose verdict differs. The
  expected number is not zero. It does not touch Outlook installs, which
  keep the provider join; it is the measured difference between what
  closes for a Mac user and for an Outlook user on the same mail. A row
  the RFC join would close and the provider join leaves open is a false
  closure to understand before the joins of slice 6 below.

### The helper

**Which process talks to Mail and EventKit.** One: Tacitus.app, the
owner's launch agent in the login session (prototype: "The shape").

| Process | Runs as | Apple events | Why |
|---|---|---|---|
| The assistant's turns and tools | `ea-bot` | none | Another user's session cannot script the owner's Mail, and EventKit gives `ea-bot` its own empty store. It asks the mediator, as today. |
| The mail mediator | the owner, a LaunchDaemon, in its sandbox | none | Its profile denies `appleevent-send`, the Apple-events service lookup, and starting `osascript` or `open` (`deploy/macos/mediator-sandbox.sh`). This stays. |
| Tacitus.app | the owner, a GUI launch agent, in its own sandbox | to Mail only | The one process with the Calendars permission and the Automation permission for Mail. |

**How the mediator asks.** It writes a request file into
`~/.ea-private/native-queue/` (the owner's, mode 0700), a folder its
sandbox may write. The helper claims the file by renaming it and writes
the answer beside it ("The protocol"). Files, not a socket: a request
can wait for a helper that is not running yet, and the answer after the
deadline is the plain error `timeout`.

**Built: it only reads.** The app has no code that changes a calendar or
a mailbox. It answers `save-draft`, `delete-draft`, `move-message`,
`set-flags`, `send-message`, `create-event`, `update-event` and
`delete-event` with `permission-denied` and serves the reads. So a request
file from any process that can write the queue gets a read at most, and
the backend's read slices need no approval check in the helper.

**Built: what it takes from the queue.** The queue is written by a weaker
process than the helper. At start the helper takes the home folder from
the account's own record, not from the environment, and checks that the
queue and its own folder are folders and not links, the owner's, with mode
0700. It opens a request without following a link and without waiting, and
takes only a regular file that the owner owns, with one name, no write bit
for others, and at most 1 MB. It writes an answer under a name it chose,
with an exclusive create that follows no link, and renames it. Anything
else is taken away, logged and answered with `bad-request`, so its sender
does not wait for the deadline. Two things get that answer and the log
line once and stay in the queue: a file macOS does not let the helper
rename (a locked file), which is never served, and a folder with something
in it, which the helper puts aside as `.<id>.work` and does not walk.

**Built: the order, and what is too late.** The helper takes the oldest
request first. A sender that gives up withdraws its request. One that is
still there after its sender's wait (the sender was ended) is taken away,
answered with `timeout` and not run. An answer that nobody took, and a file
that a helper left when it was ended, go after 10 minutes. One that macOS
does not let the helper remove (a locked file) stays, with one log line.

**A send needs more than a request file (decided, not built).** Today the
Python client refuses a gated verb without an approval, and the app has no
gated verb. Before the app gets one (`send-message`, `create-event`,
`update-event`, `delete-event`), it checks the approval itself: the request
names the one-time token, and the helper looks it up in the owner-private
confirmation store. The aim: a subverted mediator cannot send a mail or
change a meeting on this backend without a click.

The check is worth what two files are worth, the store and the scope file:
the helper must read there what the bot and the owner wrote. So before the
first gated verb is in the app, a test on a Mac proves under the mediator's
own profile that the mediator cannot change what the helper reads there.
Without that proof no gated verb leaves `refusedVerbs`.

The store as it is cannot carry that check. Python deletes the entry when it
checks the token (`graph_actions._validate_and_consume_token`), before any
helper is asked, and gives the client an approval of its own process in
place of the token. An event's entry holds only the title or the event's id,
no calendar and no time. A Mac draft's fingerprint comes from Python's own
registry (`native_accounts.draft_parts`): the text without Mail's quote, the
files on the disk. The helper cannot compute that from Mail. So:

1. **The store entry says what was approved.** For `macos` the bot adds a
   `helper` block when it mints the token: a version, the verb, the target
   (the draft, or the event), the fingerprint, the expiry in UTC seconds,
   and for a scheduled send its time. It mints at the click, or, for an
   event with no guests that needs no card, when it creates the event.
   Python's check accepts such an entry once, marks it as handed over and
   passes the token on; the entry goes after its expiry. Entries for Graph
   and Gmail do not change.
2. **The helper reads the store as it reads a request**: no link followed,
   only a plain file that the owner owns, with one name, mode 0600 and a
   size limit. A store it cannot read, a token that is not there, an entry
   with no block, one that expired, another verb or another target is
   refused with `permission-denied`.
3. **A token works once, and the helper keeps that record.** Before it
   acts, it writes a file named by the token's SHA-256 into
   `~/Library/Application Support/Tacitus/helper/used/` (the owner's, mode
   0700), with an exclusive create, and flushes it to the disk. A token
   whose record exists is refused. The mediator's sandbox cannot write that
   folder, so the same approved request placed in the queue a second time
   does nothing. This record decides, not Python's mark. A send that fails
   after it needs a new click, never a second try. A record goes only when
   the helper can read the store and the store no longer has that token, so
   a clock that is set back makes no used token good again.
4. **The approval is for a content, and the helper reads that content
   itself.** The fingerprint is a SHA-256 over a versioned list of UTF-8
   fields, each with its length before it, in the form Mail or EventKit
   returns them. Python and Swift each have the code and share one file of
   test cases; `draft_fingerprint.py` is not used here. The bot computes it
   from the fields the card shows, and takes none from an answer of the
   helper: the mediator can write in the queue, so an answer could pair one
   draft's text with another draft's fingerprint. When the two differ, the
   helper answers `changed` and the person gets a new card.
   - *Mail:* the sending account, To, Cc, Bcc, the subject, the whole text
     with Mail's quote, and the message it replies to, or that it replies to
     none. First tests, item 14, show how the helper reads that last one
     from Mail; until it can, it refuses a reply. The first version refuses
     a draft with an attachment.
   - *A new or a moved event:* the calendar, the title, the start, the end,
     all-day, how it is shown (busy, free, tentative or unavailable), the
     place and the notes, as the helper is about to write them. The video
     link and the hold's line are in the notes before the bot computes the
     fingerprint, so the card shows the final notes.
   - *A moved or a deleted event:* also the event's id, the occurrence and
     the start that EventKit reports now. For a delete, the fields above are
     the event's own.
   - *A repeating event:* a move or a delete touches the one occurrence it
     names. The helper always uses EventKit's `thisEvent`, and refuses a
     request that asks for more of the series.

   For every verb, `delete-event` too, a request with a field that is not
   named here is refused.
5. **The check covers the message that leaves.** Whether Mail's scripting
   can send a saved draft is not known: the prototype never did, it made a
   new message from the request. So either Mail sends the saved draft that
   was checked, or the helper makes a message from that draft, reads it
   back and compares it before the send. First tests, items 13 to 15,
   decide which.
6. **One draft goes once.** Beside the token's record the helper keeps one
   for the draft and its fingerprint, written before it asks Mail to send. A
   second token for the same draft and text is answered with `already-sent`,
   also when the helper does not know how the first try ended. The record
   goes when Mail itself refused the send, or when Mail answers that the
   draft is gone.
7. **Two changes to a calendar need no button, and the helper checks them
   itself.** One is an event without guests on the calendar that the scope
   file names as `ea_managed`. The other is to make or to remove a hold: the
   `[EA Hold]` line, shown as tentative, no guests, the owner's own event.
   For a change or a delete it reads the event from EventKit first. What a
   change leaves must still be such an event on the same calendar; any other
   change needs the button.
8. **A scheduled send is a record the helper holds.** The Schedule button
   mints an approval like a send's, with the time in it. The helper takes it
   at once: it checks the token and the draft, marks the token used, and
   writes its own record (the fingerprint, the time) in `scheduled/` in its
   own folder. At the time it reads the draft from Mail again and sends only
   when the fingerprint still equals its record. As for a click, it marks
   the record used before the send. When it stopped between the mark and the
   answer, it says at its next start that the result is not known, and does
   not try again. Nothing in the queue at that hour can change the time, the
   recipients or the text; a request can only cancel a held send.

One limit stays: the mediator can write a false answer into the queue, in
both directions. Tacitus can say that a mail was sent when it was not. It
can also say that a send failed when the mail went. A new click on the same
draft then sends nothing (rule 6). But a person who believes the answer can
write and approve a new draft with the same text, or add the same event
again. So after a send with no clear result, the card says to look in Sent
first.

A path inside a request (an attachment to add, a file to save) must lie
under `native-queue/files/` after it is resolved, and is opened as a
request is.

**The helper's own folder** is `~/Library/Application Support/Tacitus/helper/`
(the owner's, mode 0700). It holds the agent's log and `running.json`: the
code hash (from the kernel, not from the file on disk), the version and the
process of the app that runs now. It is
there and not under `~/.ea-private/` because the mediator's sandbox, as
installed, already refuses every write there; a folder in `~/.ea-private/`
would need a new root step on each Mac before the helper could trust it.

**Built: the helper's own sandbox.** The app puts a profile on itself at
start, so the launch agent's program stays the app and the permission
names it. Then it tries a connection and a new file in the home folder.
Both must fail with "not permitted". If the profile was not applied, or
either works, the helper prints one line, stops with code 78 and has read
no request. `Sandbox.swift` has the profile:

```
(version 1)
(allow default)
(deny network*)                         ; Mail and Calendar do the network
(deny file-write* (subpath "/"))
(allow file-write*
    (subpath "<owner>/.ea-private/native-queue")
    (subpath "<owner>/Library/Application Support/Tacitus/helper")
    (subpath "/dev"))
(deny file-read* file-write*            ; the mediator's HIDDEN list
    (subpath "<owner>/Library/Mail")    ; and so Mail's store: scripting only
    ...)
(deny appleevent-send)
(allow appleevent-send (appleevent-destination "com.apple.mail"))
(deny process-exec)
(allow process-exec (literal "/usr/bin/osascript"))
(deny lsopen)                           ; opens no other app
(deny job-creation)                     ; and leaves no job behind
(deny file-mount file-mount-update file-unmount)
(deny user-preference-write)
(deny mach-lookup                       ; downloads and the keychain
    (global-name "com.apple.nsurlsessiond")
    (global-name "com.apple.SecurityServer")
    ...)
```

The helper mounts and unmounts nothing, and the services of the system that
do are out of its reach.

`call` in an owner's shell gets the same profile with no folder to write
in. The profile limits what can leave and what can change. It does not
hide the owner's other files from the helper: EventKit, Contacts and
`osascript` read more places than a list could hold. The ways out it
leaves are an answer in the queue and Mail itself, and the app has no verb
that tells Mail to send.

To verify on a Mac with an account: EventKit, Contacts and `osascript`
read under this profile, and a profile applied after launch keeps the
permission prompts attached to the app. If a read fails there, look first
at the two hidden folders `Library/Group Containers/` and
`Library/Containers/`.

**The prompts, and which app they name.** Two, each once: Calendars (full
access) and Automation of Mail. Contacts is off unless the scope file
turns it on; without it `resolve-contact` answers from the people the
ledger knows. macOS gives a permission to the responsible process. For a
launch agent whose program is the app, that is Tacitus. A tool started
from a terminal asks as the terminal, and every script run there then
shares the permission; over SSH the asker is the SSH server's helper.
That is why setup's account list, which today asks from Terminal
(issue #861, option A), moves to the helper (option B) once the helper is
installed before the accounts step: no prompt names Terminal on a new
install.

**Mail has its own thread.** A search in Mail can take more than a minute,
and a Mail that hangs does not answer at all. So the main thread takes every
request, answers the ones for calendars, contacts and `status` itself, and
gives a Mail request to a second thread (`Mail.swift`). Mail requests run one
after the other. While one runs, the next stays in the queue as a file: its
sender can still withdraw it, and an update or a stop leaves it to the next
app.

| Limit | Seconds | Where |
|---|---|---|
| The sender of a calendar, contacts or status request waits | 60 | `DEFAULT_TIMEOUT_S`, `appWait` |
| The sender of a Mail request waits | 110 | `MAIL_TIMEOUT_S`, `mailWait` |
| All requests of one command, together | 110 | `time_limit` |
| The least time left for one more request of a command | 5 | `LEAST_WAIT_S` |
| `mail.js` may run, for a search | 105 | `mailSearchLimit` |
| `mail.js` may run, for another read | 90 | `mailLimit` |
| Mail stops this long before its sender does | 3 | `answerMargin` |
| The mail mediator ends one command | 120 | `mail_mediator.EXEC_TIMEOUT_S` |

The time a request spends behind another one counts. So the helper ends
`mail.js` at its limit or 3 seconds before the sender stops waiting,
whichever comes first, and the sender gets `timeout` from the helper. A
request with less time than that left is not run. A test holds the numbers of
both sides together.

**One command, one limit.** A listing asks Mail once for each account, a reply
looks for its message and then saves the draft. All the requests of one client
method share 110 seconds, so the command ends with a reason before the
mediator ends it. When the time runs out, the error is `timeout`; a request
for one account names it, and says so when Mail was not asked. The messages
already read from the other accounts are not returned, since they would look
like all the mail. An edit or a send that is done stands when no time is left
to delete the old draft: the answer carries a warning that a copy may still be
in Drafts. Each method starts with the whole time, so a scheduled job that
runs on has it for each read. A command that calls more than one method, also
of the calendar, opens `native_accounts.time_limit()` around them.

- **No prompt from a read.** Before a Mail read the helper asks macOS, with no
  prompt, whether it may read Mail, and answers `not-determined` or
  `permission-denied`. Only `request-access` shows the prompt. A Mail that is
  closed has no state to ask for: the read answers `mail-not-running` and
  sends Mail nothing.
- **An update** can still make a calendar, contacts or `status` request time
  out. An app that was replaced on disk takes no more requests, of any kind,
  and the new one starts when the Mail request that runs has ended, after up
  to 105 seconds. What macOS answers about permissions to an app whose file
  was replaced has not been measured, so the old app does not go on with the
  calendars.
- **A stop** (a logout, `launchctl bootout`) ends the script, answers the
  sender of the Mail request that runs, and then stops, in about a second.
- **A crash** gives that sender no answer, so it waits to its limit. The
  script runs on until it ends by itself, since it has its own process group.
- **A request that macOS does not give back** 10 seconds after its sender's
  wait stops the helper, and the launch agent starts a new one.
- To verify at a Mac's screen, with Mail open: `status` while the real Mail
  hangs. `status` asks macOS for the Mail permission too, and the tests use a
  stand-in for the script.

The main thread serves one request at a time, so it waits 15 seconds for a
person at a prompt. Then it answers `request-access` with `waiting: true`
and serves the next request; the prompt stays on the screen, and its answer
counts when it comes. The owner's command asks again for five minutes. To
verify at a Mac's screen: a prompt left open does not hold the agent.

**The app is built once and shipped.** Issue #990 has the decision: no
Apple Developer Program membership. The app is a bundle for Apple and
Intel processors, signed ad hoc, with the name Tacitus and its icon, so a
Mac needs no compiler and the prompts and System Settings show a name the
person knows.

- **What decides its bytes** is in `deploy/macos/tacitus-native/app/` and
  nowhere else. `build-app.sh <out-dir>` makes `Tacitus.app`,
  `Tacitus.app.zip` and `app.json` (the zip's sha256 and size, the code
  hash of each processor's half). It installs nothing.
- **It goes to** `~/Applications/Tacitus.app`, which the owner can write
  without a password.
- **An update that leaves it alone keeps the same app**, byte for byte, so
  its permissions stay. An update that changes it is a new code hash, and
  macOS is expected to ask again (to verify). The running helper looks
  before each request, and five times a second when idle, whether the app
  on disk is still the one it started from; when it is another, it takes no
  more, waits for the Mail request that runs, and stops, and the launch agent
  starts the new one. At
  start it compares the code hash the kernel runs with the one on disk, so
  a swap during the start stops it too.
- **Who builds it and who brings it** are the next two sections.
- **If the test at a Mac's screen fails** (a Gatekeeper warning, a prompt
  with another name, a permission lost over an update that left the app
  alone), Apple signing is looked at again.

### The build on GitHub

`.github/workflows/mac-helper.yml` builds the app when its source changes
on `main`. It is not a job of `release.yml`: a release is made several
times a day, and the app must stay the same bytes until its source
changes.

```mermaid
flowchart TB
    merge["A pull request that changes app/ is merged"] --> due{"Is there a build<br/>of this source?"}
    due -->|yes| stop["Nothing to do"]
    due -->|no| build["build: a macOS runner makes the app and its record"]
    build --> try["try: another macOS runner starts that very app<br/>and runs the live tests on it"]
    try --> publish["publish: attest the app,<br/>make the prerelease mac-helper-&lt;source&gt;"]
    publish --> pr["A developer's pull request with the new helper.json"]
    pr --> check{"CI: built by this workflow<br/>from a commit of main?"}
    check -->|no| red["The pull request stays red"]
    check -->|yes| signed["Merged; the next signed release names the new app"]
    signed --> mac["Each Mac that has the app takes it<br/>within about an hour"]
```

*Figure 1. From a change of the app's source to the app on a Mac. The two
merges are the two moments a person decides.*

**One source, one build.** The name of a source is git's id of the folder
`deploy/macos/tacitus-native/app/`, and its release is `mac-helper-` with
the first 12 digits. The same source built by a newer compiler is another
app to macOS, and every Mac would ask for its permissions again. So the
workflow stops when the release or the record of a source is there. A
release whose app is lost gets the same bytes back from a Mac or from the
workflow's artifact (kept 7 days). It is not built again; if the bytes are
gone everywhere, change the source.

**The record** is `deploy/macos/tacitus-native/helper.json`, five fields
and no others:

```
{
 "release": "mac-helper-<first 12 digits of source>",
 "sha256": "<of Tacitus.app.zip>",
 "size": <bytes>,
 "cdhash": {"arm64": "<40 digits>", "x86_64": "<40 digits>"},
 "source": "<git's id of app/>"
}
```

A Mac trusts the app because of this file, not because of the GitHub
release: the file is in the tree of a signed release, so the app is
checked against the same signature as the code ([updates.md](updates.md),
"Supply chain"). Someone who can write to the repository's releases can
make a download fail and cannot change what is installed.

**Steps for a new app** (a developer, then the owner):

1. Merge the change of `app/`. The workflow makes the prerelease; its
   summary shows the record.
   The step "Make the release" fails when another change under
   `.github/workflows/` reached `main` while the workflow ran: GitHub does
   not let this run's token make a release at the older commit, and a
   re-run of the same run has the same commit. Start the workflow again
   from `main`: `gh workflow run mac-helper.yml --ref main`. Nothing is
   released in between.
2. On a branch: `python3 scripts/dev/mac_helper_record.py fetch
   mac-helper-<source>`. It downloads the app, compares it with the record
   in the release and writes `helper.json`. Open a pull request with that
   one file.
3. CI's `mac-helper-record` job downloads the app again and asks GitHub's
   attestation which workflow built it, from which commit. It fails unless
   the answer is this workflow, a GitHub runner, and a commit of `main`
   whose `app/` is the recorded source. The macOS job starts that app and
   exchanges it for another under a launch agent.
4. The owner merges it. **This merge is the one that can cost every Mac
   its permissions**, so a change of the app waits until it is worth that.
   Between the two merges `app/` is newer than the app that Macs run; that
   is allowed.

**What the workflow does not trust.** It has no secret. The job that
builds installs no package. The record goes from the build to the release
as a job output, so the job that runs the tests cannot change it, and the
job that can write a release checks out no code of this repository and
compares the app with the record first. The runner's compiler and GitHub
itself are trusted.

### The app on a Mac

`scripts/native_app.py` runs as the owner, never with `sudo`, and needs
only what macOS brings (`curl`, `ditto`, `codesign`, `launchctl`).

| Command | What it does |
|---|---|
| `install` | fetches the recorded app, checks it, puts it in `~/Applications`, writes the launch agent and starts it. Run again, it repairs what is missing |
| `ensure` | what the hourly updater runs ([updates.md](updates.md), "The Mac app"): the same for a Mac whose owner asked for the app; nothing on any other |
| `status [--json]` | the recorded, the installed and the running app, and the last error |
| `remove` | stops the app and takes it and its launch agent away |

**The owner asked for it** when the launch agent's file is there and starts
a Tacitus.app. No other setting says so, and an update never puts the app
on a Mac that has none. The helper that `build.sh --install` of an older
release built has an agent of the same name and another program: the hourly
run and the doctor's row leave it alone. `install` puts the app in its
place; the old program in `/usr/local/libexec/tacitus-native` can then be
deleted. An app put there by hand ("First tests", step 1) counts as asked
for.

**The check.** The size and the sha256 of the download, before it is
unpacked; then macOS's own check that the unpacked app is whole, with one
of the two recorded code hashes, for both processors.

**The exchange.** The new app lies in
`~/Library/Application Support/Tacitus/app/` (mode 0700) and changes places
with the old one in one step (`renamex_np`, `RENAME_SWAP`), so there is a
whole app at the path at every moment. The running app sees that it is
another one, finishes the requests it has begun and stops; the launch agent
starts the new one with the rest of the queue. The script waits up to 180 seconds for the old app to stop, then
up to 90 seconds for the new one to run and to stay. Then the old one is
deleted.

| What goes wrong | What the Mac has after it |
|---|---|
| The download fails, or is not the recorded app | The old app, still running. The hourly run tries again after 1, 2, 4, 8, 16, then 24 hours; `install` tries at once |
| The new app does not start, or does not stay | The old app is put back and runs. The hourly run does not try that app again; the next record or `install` does |
| The old app is still at work after 180 seconds | It runs on. The new app is in place, with the old copy kept, and starts when the old one stops; the next run looks whether it did. `install` run then ends the old app |
| The launch agent changed and macOS did not load it again | No running app until the next run, which loads it. An agent the owner turned off stays off |
| Power loss, or the script is stopped | One whole app, the old or the new. The next run finishes the exchange |
| Nobody is logged in at the screen | The new app is in place and starts at the next login; the next run looks whether it did |
| The record names an older app (a rollback) | That older app, by the same way |
| GitHub has no build of the new source | Nothing changes: a release names the app it has a record for |
| macOS drops the permissions | The app runs, and the doctor's row for the permission says what to do |

The doctor's row is `the Tacitus app`. It fails when the app was asked for
and does not run, and warns when another app runs than the release names.

### The gaps, and what the app says

"Verb mapping" above has every verb. These are the ones where Mail and
EventKit cannot do what Graph does. The rule for all of them: the verb
answers `unsupported` or does the lesser thing, and the person reads one
plain sentence. Nothing is skipped silently.

| Gap | What happens on this backend | What the app says |
|---|---|---|
| Categories | Mail has none. The tagger's labels live in the owner-private store and show in Tacitus only. The Outlook-category job is not installed. | At setup: "Labels show here, not in Mail." |
| Snooze | A flag, a move to Archive, and the local wake list. The wake needs this Mac awake with Mail open. | "Snoozed until 9:00. It comes back when this Mac is awake." |
| Sent-mail signals | Read from each account's Sent mailbox after Mail syncs it. A reply sent from the phone counts when this Mac's Mail has seen it. A meeting answer given in Calendar never reaches Sent; it is read from the event's own status. | The briefing's first line, when the last good read is more than two hours old: "Mail on this Mac was last read at 7:12." |
| Drafts with attachments | Mail's scripting can add an attachment to a new message; whether it survives a save to Drafts is not verified (First tests, item 13). Until it is, `attach-file` answers `unsupported`. | "On this Mac I cannot attach a file to a draft yet. The draft is in Mail's Drafts; add the file there: <path>." |
| Reply threading | A script cannot set In-Reply-To or References on a new message. Only Mail's own `reply` command threads, and its text and recipients must then be replaced (items 13 and 14). When that fails the draft is a new message with the same subject. | On the Send card: "Not threaded: Mail would not make this a reply." The person decides. |
| Editing a draft | Mail keeps no editable draft for a script. An edit saves a new draft and deletes the old one, and the earlier approval no longer fits it. A change the person makes in Mail is seen at send time, when the helper reads the draft from Mail and compares it with what was approved. | A new Send card: "You changed this draft in Mail. This is what will go." |
| Send behind the Send button | The helper verifies the token, marks it used, checks the draft in Mail against the approved content, then tells Mail to send. Mail answers before the message leaves; a failure in Mail's outbox (offline, a password prompt) reaches no script. So the helper looks for the Message-ID in Sent for up to a minute. | "Sent." only when it is in Sent. Else: "Handed to Mail. It is not in Sent yet; I will check again." and a health line if it never arrives. |
| Scheduled send | The helper holds its own record from the moment of the Schedule click and sends at the time, so this Mac must be awake then. A draft that changed since the click is not sent; the person gets a new card. | Before the person confirms: "This Mac must be awake at 8:00. If it sleeps, the mail goes when it wakes." |
| A calendar that cannot be read | The read fails as a whole; the solver gives no time ("Read the calendars on this Mac"). | "The Mac does not let Tacitus read your calendars. On the Mac, open System Settings, Privacy & Security, Calendars, and give Tacitus full access. Your calendar was not read, so no time can be called free." |
| Every change to a calendar, until slice 10 | `create-event`, `update-event`, `delete-event` and `clear-hold` answer `unsupported` before an approval is used, and nothing stages one for the main calendar. | "Tacitus can read the calendars on your Mac but cannot add, move or delete events there. Make the change in the Calendar app." |
| Invitations | EventKit cannot add attendees or send an invitation. An event with guests answers `unsupported`; the event is made on the owner's calendar without them. | "Calendar on this Mac cannot invite for me. The event is on your calendar; add the guests in Calendar." |
| Other people's free/busy | None without a provider ("Other people's free/busy"). | "I could not see their calendars. I offered times; they pick." |
| Search | A scan in Mail, over the scope's mailboxes and `search_days`. | "I searched the last 90 days of Inbox, Sent and Archive." |
| A message Mail has not downloaded, an attachment not fetched | The read fails with `not-found`. | "Mail on this Mac has not downloaded that message yet." |
| Formatting | Text only. | Nothing; the draft is plain text. |

**What Mail scripting does badly.** This is the weak half of the backend,
and the build order below puts it last for that reason.

- **Speed.** Every property of every message is one Apple event unless it
  is read in bulk for a whole mailbox. A `whose` filter runs inside Mail,
  on its main thread: a slow one makes Mail show the busy cursor to the
  person. So no verb reads message by message over more than 200
  messages; lists use bulk reads of ids and dates; `ledger_sync`'s inbox
  index is one bulk read. The probe's M7, M8 and M10 lines are the first
  measurements. The gate: when the bulk read of a 20,000-message inbox
  takes more than ten seconds, the index runs hourly on this backend, not
  every tick, and searches keep to 30 days.
- **Reliability.** An Apple event to a busy Mail times out (error -1712),
  and the helper answers `timeout`.
  A password or certificate dialog in Mail blocks every script until the
  person answers it. After a macOS upgrade Mail rebuilds its store for
  minutes to hours. The scripting dictionary is no contract: Apple
  changes its behaviour between releases without notice, and this
  backend finds out when a verb fails. Every verb has a deadline, the
  helper ends the `osascript` child at the deadline, a read is tried once
  more, and a send is never tried twice.
- **A Mac that sleeps.** Nothing runs: no intake, no closure, no scheduled
  send, no wake of a snoozed message. The helper is a login-session agent,
  so it also stops at logout, and after a restart nothing runs until the
  person logs in. The scheduled jobs that were missed run once at wake.
  The 7:00 briefing needs the Mac awake at 7:00 (`pmset repeat
  wakeorpoweron`, an optional root step). The app never hides this: every
  briefing and the health page carry the time of the last good read.
- **Mail must be open.** The product's helper opens Mail in the background
  when a request finds it closed (the person chose this backend at setup;
  the probe, which is a guest, never does without a yes).
- **Identity.** The Message-ID is the only stable id, and the sender
  wrote it. A message without one has no handle and is skipped; each
  read logs how many. The same message in two mailboxes (Gmail's Inbox
  and All Mail) is one message when sender, sent date and subject agree
  too; two different messages with one Message-ID resolve to neither
  ("The row key"). Mail that comes both directly and through a list that
  tags the subject is such a pair: the person opens it in Mail.

EventKit is the strong half: a real framework, quick, and reliable. Its
two holes are invitations and other people's free/busy.

### The switch to Graph

1. **Detecting a working sign-in.** The doctor already checks the
   Microsoft sign-in on every install. On a `macos` install a weekly
   check, and the end of setup's sign-in step, ask Graph for the mailbox's
   own address with the mail and calendar scopes. A switch is offered
   only when that address is one of the Exchange account's addresses in
   the scope file: the same mailbox, reached another way.
2. **Offering it.** Never automatic. One card on Home and one line in the
   briefing: "Your Microsoft sign-in works now. I can read your work mail
   and calendar through it, not through Mail on this Mac. It is faster,
   and it works when Mail is closed. Your tasks stay. [Switch] [Not now]".
   `mail.backend` names one backend today, so the card also says what
   stops: "Your iCloud mail will no longer be read." Reading Graph for one
   account and the Mac for the others at once is a later change.
3. **Re-keying** (`backend_switch.py`, an owner command with `--dry-run`
   first; the card runs it):
   - It refuses while a draft confirmation or a staged event waits: the
     person sends or drops those first.
   - It pauses intake and keeps a copy of the ledger and the project
     store beside them.
   - For every row that is open, or was closed in the last 30 days, the
     resolver turns its Message-ID into Graph's message id and
     conversation id, and both are written; the row's line stays. A
     Message-ID that more than one message answers to is not re-keyed:
     the row is treated as the next point says, and listed. The same
     map re-keys `case_parts`, `project_messages` (the table under "The
     row key" says how each reaches a line), the chat's thread map, the
     kept-mail records and the snooze list. The sent index is a cache and
     is rebuilt.
   - A row whose message Graph does not have (it was deleted, or it came
     from the iCloud account) keeps its RFC ids, loses its
     `conversation_id`, and is listed in the result. It stays open, joins
     through the empty-cache fallback if its mail appears, and otherwise
     closes by hand.
   - Event handles are re-keyed by the calendar UID (EventKit's external
     identifier against Graph's `iCalUId`) for the events that rows and
     holds name. An EA hold is found again by its `[EA Hold]` note and
     gets the category. When the EA-Managed calendar is one only the Mac
     sees, the calendar stays on `macos` and the card says so.
   - It writes the owner's copy of the choice, then the resident's, runs
     the doctor, and resumes intake.
   - `backend_switch.py undo` restores the copies and the choice for 14
     days, while the helper is still installed.
4. **What stays behind.** Local labels: the card offers to write them to
   the mailbox as Outlook categories. Flags that snooze set in Mail stay
   flags. Drafts the EA saved in Mail stay in Drafts. The helper stays
   installed and idle, and its two permissions stay until the person
   removes them (System Settings > Privacy & Security); the result says
   so. The scope file stays, for the undo.

### The order of build

Each slice is one pull request. "On Linux and in CI" is what its tests
prove with the fake helper (`native_accounts.FakeNativeHelper`) and CI's
macOS runner, which has no account and cannot answer a prompt. "On a real
Mac" is what only a person at a Mac with real accounts can prove.

| # | Slice | On Linux and in CI | On a real Mac |
|---|---|---|---|
| 0 | The probe (built; [dev/mac-accounts-probe.md](dev/mac-accounts-probe.md)) | masking and the report against a made-up Mac; the hand-over to Terminal with stand-ins; on the test Mac: the empty case, the SSH case, the start time | a contributor's report with an Exchange account: account type, mailbox names, bulk-read times, Message-ID form, threading headers, the prompt texts |
| 1 | RFC ids beside rows, the resolver, `thread_keys.py check` (built) | intake fills the side table on Graph and Gmail fixtures; the grep test that no join reads it; a duplicate Message-ID resolves to `ambiguous`; `check` is bounded and writes nothing | the owner runs `check` on the Outlook mailbox (read-only; counts) |
| 2 | The helper as a product part: an app that only reads, its own sandbox, the queue checks (built); the build on GitHub, the install and the update of it (built; `helper.json` has the record of the first build) | CI's macOS job builds it, runs `version` and `status`, and checks that the profile refuses a write outside the queue and its own folder, any network, any program but `osascript`; that it does not start unconfined; that a verb that changes something, a link and a file with a second name are refused; an app exchanged for another under a launch agent, and a dead one exchanged back; the recorded app fetched, checked and started | no Gatekeeper warning; the prompts name Tacitus; a changed app asks again and the same app does not (First tests, items 1 to 4) |
| 3 | Calendar read through the seam (built): `macos` in `accounts.WIRED` for calendars, turned on by hand | `CALENDAR_CONTRACT` against the fake; the solver skips non-blocking calendars; doctor rows | Exchange, Google and iCloud calendars, recurring and all-day events (items 5 and 6). The first thing a Mac user sees work. |
| 4 | Mail read: the mail contract and the readers' reads, with the time budgets, turned on by hand (built), and the resolver on the Mac's handles | `tests/test_accounts.py` holds the native client to both contracts; the budgets with a slow fake; `tests/test_mac_mail.py`: each verb with a Graph client that fails the test when it is asked | a large inbox: every read inside its budget, Mail still usable meanwhile (items 8 to 12) |
| 5 | Setup: the scope file from the picks and the helper installed with them (built; setup says "Not yet" to such a pick, issue #862), the account list through the helper (issue #861, option B). After it, a nightly test Mac: a fresh install that reads made-up accounts, with an on-premises model under a key of its own, one call at a time, at night | setup against the fake helper; the install check on the test Mac to the accounts step | a new Mac, from install to a first briefing, with a throwaway account |
| 6 | Closure on this backend: the owner's reply and his answer to an invite from the Sent mailboxes, the thread root as the join, `ledger_sync`'s states (built); an acknowledgement asks. Open: the meeting answer from the event's status, which needs the event's time of change from the app; `thread_keys.py shadow` with the closure corpus replayed under both joins, and the empty-cache fallback join with its closing rule, which only the switch (slice 11) needs | `tests/test_native_closure.py`: made-up threads read through the fake helper; only the copy in a Sent mailbox is the owner's reply, a duplicate Message-ID and a read that failed close nothing | how soon a reply from the phone is in Sent and under which address; that the threading headers survive in each account kind; which mailbox holds the sent copy after an archive; whether an answer given in Calendar is in Sent; a week in shadow on a contributor's Mac, verdicts compared by hand |
| 7 | Drafts: new, reply, edit, delete, the pre-send check | the draft registry and the fingerprints against the fake; a healed reply target is never a message from someone who was not on the thread | Mail's real behaviour: Drafts mailbox, signature, threading, the server's copy (items 13, 14, 16) |
| 8 | Send behind the button, with the helper's own check of the approval ("The helper"), the look in Sent, scheduled send | the token check end to end, against the fake and the built app; a request with no token or a used one sends nothing, nor does a new token for a draft that went; a draft changed after the click is refused; a scheduled send whose queue entry or draft changed sends nothing; a send that never reaches Sent | a real send from each account kind, threading at the recipient (item 15) |
| 9 | Inbox state: archive, mark read, snooze, local labels | the moves recorded for `ledger_sync`; the wake list | Archive per account kind, Gmail's All Mail (item 17) |
| 10 | Events: create without guests, move, delete, holds, with the helper's own check of the approval ("The helper") | the gate and the two cases with no button, against the fake and the built app; no token, a used one, an event changed after the click, or a request for the rest of a series changes nothing | each calendar kind; whether attendees are told of a move (items 7 and 21) |
| 11 | The switch, after the replay in slice 6: the check, the card, `backend_switch.py` with dry run and undo | a fixture ledger re-keyed against a fake Graph, and back | one real switch. It needs an account that is in Mail and has a Graph sign-in: a throwaway Microsoft 365 test tenant, since nothing of the owner's goes on a test Mac |

**Built now.** Slices 0 to 4 are built. On a Mac, Tacitus can read the
calendars and the mail when a person turns that on by hand, and a reply in
Sent closes its row (slice 6, but for its open parts). It sends and changes
nothing there. The open work is issue #520.

**What starts when.** Slice 10 starts when items 1 to 6 of "First tests on
a Mac" pass on a real Mac. Slices 7 and 9 start when items 8 to 14, 16 and 17 have an answer. Slice 8 comes after slice 7 and
item 15. The app has no verb for items 7, 13 to 17 and 21, so a person tries
those with a script outside the app, on throwaway accounts. A verb leaves
the app's `refusedVerbs` only in the pull request that adds its check. For
the verbs of slices 7 and 9, which have no button, the check is that the
helper itself refuses a mailbox that the scope file does not name.

**What no test reaches without a real account:** the texts of the prompts
and what they name; Mail's mailbox names per account kind; every speed
number; whether a script-made reply threads and keeps its text; whether a
draft with an attachment survives; whether a send reaches Sent and how
long that takes; what Exchange and Google do when EventKit moves a
meeting; sleep, wake, logout and a FileVault restart; a tenant that
refuses Mail's sign-in.

**Where the wiring goes.** `accounts.WIRED` has `macos` for calendars and for
mail; the readers (`preprocess.py`, `closure_scrubber`,
`ledger_sync`, `scheduling_engine._fetch_all_events`) already take their
client from `accounts.mail()` and `accounts.calendar()`, behind the
owner-private choice, as `gmail` and `google` are. The mail reads of
`graph_actions.py` do too (`graph_actions.mail_client()`). Slices 7 to 10
give the commands that call Graph directly (snooze, categories,
folders, file contents, the pre-send check) a native branch with the same
JSON shapes.

## First tests on a Mac

The probe `scripts/dev/mac_accounts_probe`
([dev/mac-accounts-probe.md](dev/mac-accounts-probe.md)) answers several
read questions from a terminal, with no build required. It covers the
permission states and the app that holds them (item 3, with the prompts
naming the terminal, not the helper), the calendars and their fields
(items 5 and 6), the mailbox names per kind of account (item 8), the time
to read every inbox date (item 9), the form of Mail's `message id` and a
lookup by it (item 10), and which threading headers each message carries
and whether Mail gives a conversation id (item 12). The probe only reads,
so items 7 and 13 to 17 are not covered by it.

What holds on a Mac with no account, reached over SSH (macOS 26, Command
Line Tools without Xcode): a run with nothing allowed takes about half a
second; one `osascript` call that loads EventKit or CoreServices answers
in about 0.05 seconds; a Calendars request over SSH with nobody at the
screen waits its full two minutes and comes back with no answer, the
state still "not determined"; with Mail closed the Automation check
answers -600 and no Apple event is sent; `open` cannot start Mail with
nobody logged in; `sdef` needs Xcode.

The steps are listed in order. Each later step assumes the earlier ones
are complete.

1. With a record in the release: `python3 scripts/native_app.py install`.
   The app starts with no Gatekeeper warning, and Login Items & Extensions
   shows it once, as Tacitus.
   With no record, by hand: `build-app.sh <out-dir>` builds with the
   Command Line Tools on macOS 14 and 15 (macOS 26 does). Copy the app to
   `~/Applications`, make
   `~/.ea-private/native-queue` and
   `~/Library/Application Support/Tacitus/helper` (both `mkdir -p`, then
   `chmod 700`), fill the two marks of `org.ea-system.tacitus-native.plist.in`,
   put it in `~/Library/LaunchAgents/` and load it with
   `launchctl bootstrap gui/$(id -u) <plist>`.
2. `~/Applications/Tacitus.app/Contents/MacOS/Tacitus version`; `echo
   '{...status...}' | .../Tacitus call` from Terminal (expect
   Terminal-attributed answers).
3. `request-access` through the agent shows three prompts that name
   Tacitus, with its icon; Privacy & Security lists it under Calendars,
   Contacts and Automation > Mail; Login Items & Extensions names it too.
4. An update of Tacitus that leaves the app alone keeps the grants (issue
   #990 rests on this). A changed app: macOS asks again, and does not
   refuse without a prompt. The hourly updater may exchange the app with
   no prompt about managing other apps.
5. `list-calendars` shows the Exchange, Google and iCloud calendars, and
   the ids survive a restart.
6. `list-events` for a week: recurring occurrences, all-day end dates,
   availability per source.
7. `create-event` on each source; which support `tentative`.
8. `mail-status` and `list-mailboxes`: the real mailbox names per account
   kind (`ROLE_DEFAULTS`).
9. `list-messages` on a large inbox: time for the bulk id and date reads,
   and for detail `ids`. A window or a search that matches nothing answers
   an empty list, not an error.
10. Mail's `message id` property: with or without angle brackets;
    `messages.byId()` works. The headers, dates and recipients of a draft, a
    sent message and a message not yet downloaded answer a value: an error
    there ends the read of the whole mailbox. `list-mailboxes` names the
    account's own mailbox for deleted mail.
11. `search-messages`: nested `_and` / `_or` in `whose`; the cost of
    `content contains`.
12. `find-thread`: the cost of `allHeaders contains` over 90 days, and over
    the whole of a large mailbox (a thread whose root message is older, or is
    not in the scope).
13. `save-draft`: `save()` or `close` with saving; which Drafts mailbox;
    the Message-ID is readable; whether Mail adds a signature.
14. `Mail.reply` with `openingWindow: false` returns an outgoing message,
    its content can be set, its recipients replaced, and its threading
    headers survive.
15. `send-message` sends from the right account, leaves a copy in Sent,
    and threads at a Gmail and an Outlook recipient.
16. `delete-draft` removes the server's copy too.
17. `move-message` to Archive; Gmail's All Mail behaviour.
18. As ea-bot: `osascript` to the owner's Mail and EventKit for the
    owner's calendars both fail.
19. From the mediator's LaunchDaemon: the same calls fail (the reason for
    the agent).
20. Calendar.app scripting: an added attendee gets an invitation on
    Exchange and on Google, or not.
21. EventKit: moving or deleting a meeting the owner organizes notifies
    the attendees, or not.
22. Mail not running: the errors; whether the agent should open Mail.
23. Sleep, wake, log out, FileVault unlock.

## Code map

| File | What |
|---|---|
| `preprocessor/native_accounts.py` | the protocol, the transports, `NativeHelper` and its gated-verb rule, the handles, `NativeScope` and `backends()`, `NativeMailClient`, `NativeCalendarClient`, `DraftRegistry`, `FakeNativeHelper`, the doctor rows, the owner CLI |
| `preprocessor/availability.py` | the providers `graph`, `owa`, `none`, `LocalFirst`, the seam `scheduling_engine._schedule_detail` calls |
| `preprocessor/ea_config.py` | `mail.backend`, `calendar.backend`, `availability.provider` and `get_backends()` |
| `preprocessor/accounts.py` | the seam the readers take their mail and calendar client from, the contract a backend meets, the doctor's backend rows |
| `preprocessor/thread_keys.py` | the mail ids beside a ledger row (the `thread_keys` table): `fill`, `backfill`, `compare`, `status`, the rule in `usable`, and from a line to the message now: `resolve`, `check` |
| `scripts/ea-doctor.py` | `check_native_accounts`; `check_backends` fails a backend the seam has not wired |
| `deploy/macos/tacitus-native/app/main.swift` | the helper: the reads of EventKit and Contacts, the permission checks, the refused verbs, `call`, `serve` and `version` |
| `deploy/macos/tacitus-native/app/Mail.swift` | the thread for Mail, its limits, the Mail permission, the run of `mail.js` |
| `deploy/macos/tacitus-native/app/Sandbox.swift` | the start checks of the folders, the profile, the proof that it holds |
| `deploy/macos/tacitus-native/app/Queue.swift` | what the helper takes from the queue and in which order, `running.json`, the stop after an update or a signal |
| `deploy/macos/tacitus-native/app/Prompt.swift` | how long a request waits for a person at a permission prompt |
| `deploy/macos/tacitus-native/app/mail.js` | the Mail reads, JXA, built into the program |
| `deploy/macos/tacitus-native/app/Info.plist`, `entitlements.plist`, `Tacitus.icns` | the bundle: name, icon, why it asks, what it may ask for |
| `deploy/macos/tacitus-native/app/build-app.sh` | the app for both processors, signed ad hoc, and `app.json`; installs nothing |
| `.github/workflows/mac-helper.yml` | the app built once for each source, tried, attested, and kept in the prerelease `mac-helper-<source>` |
| `scripts/dev/mac_helper_record.py` | the record of a build: `due` and `make` for the workflow, `fetch` for a developer, `check` for CI |
| `scripts/native_app.py` | the app on a Mac: `install`, `ensure`, `status`, `remove`, and the doctor's row |
| `tests/test_native_app.py`, `tests/test_mac_helper_release.py` | the exchange and each way it fails, against a made-up Mac; the record, the workflow's rules and the check |
| `tests/test_native_helper_app.py`, `tests/test_native_helper_live.py`, `tests/native_helper_probe.swift` | the app's files on any OS; the app built and run on a Mac; the probe that tries each way out of the profile |
| `deploy/macos/tacitus-native/org.ea-system.tacitus-native.plist.in` | the owner's launch agent |
| `deploy/macos/tacitus-native/native-accounts.example.json` | the scope file to copy |
| `scripts/dev/mac_accounts_probe`, `mac_accounts_probe.py`, `mac_accounts_probe_jxa/` | the read-only probe of a Mac's own accounts |

## Sources

- Accounts framework (deprecated): https://developer.apple.com/documentation/accounts
- Add your email and other accounts on Mac:
  https://support.apple.com/guide/mac-help/add-your-email-and-other-accounts-mh35565/mac
- `requestFullAccessToEvents(completion:)`:
  https://developer.apple.com/documentation/eventkit/ekeventstore/requestfullaccesstoevents(completion:)
- `NSCalendarsFullAccessUsageDescription`:
  https://developer.apple.com/documentation/bundleresources/information-property-list/nscalendarsfullaccessusagedescription
- `EKSourceType`: https://developer.apple.com/documentation/eventkit/eksourcetype
- `EKCalendarItem.attendees`:
  https://developer.apple.com/documentation/eventkit/ekcalendaritem/attendees
- `EKParticipant`: https://developer.apple.com/documentation/eventkit/ekparticipant
- `EKEventStore`: https://developer.apple.com/documentation/eventkit/ekeventstore
- Calendar Scripting Guide, "Add an Attendee to an Event":
  https://developer.apple.com/library/archive/documentation/AppleApplications/Conceptual/CalendarScriptingGuide/Calendar-AddanAttendeetoanEvent.html
- `predicateForEvents(withStart:end:calendars:)`:
  https://developer.apple.com/documentation/eventkit/ekeventstore/predicateforevents(withstart:end:calendars:)
- `EKEvent.eventIdentifier`:
  https://developer.apple.com/documentation/eventkit/ekevent/eventidentifier
- `calendarItemExternalIdentifier`:
  https://developer.apple.com/documentation/eventkit/ekcalendaritem/calendaritemexternalidentifier
- `NSAppleEventsUsageDescription`:
  https://developer.apple.com/documentation/bundleresources/information-property-list/nsappleeventsusagedescription
- JavaScript for Automation, OS X 10.10 release notes:
  https://developer.apple.com/library/archive/releasenotes/InterapplicationCommunication/RN-JavaScriptForAutomation/Articles/OSX10-10.html
- `AEDeterminePermissionToAutomateTarget` (header documentation):
  https://docs.rs/objc2-core-services/0.3.2/objc2_core_services/fn.AEDeterminePermissionToAutomateTarget.html
  ; https://developer.apple.com/forums/thread/130949
- Mojave privacy protection and Full Disk Access:
  https://eclecticlight.co/2018/09/17/managing-mojaves-privacy-protection-privacy-controls/
- `CNContactStore.requestAccess(for:completionHandler:)`:
  https://developer.apple.com/documentation/contacts/cncontactstore/requestaccess(for:completionhandler:)
- `NSContactsUsageDescription`:
  https://developer.apple.com/documentation/bundleresources/information-property-list/nscontactsusagedescription
- `CNContact.predicateForContacts(matchingEmailAddress:)`:
  https://developer.apple.com/documentation/contacts/cncontact/predicateforcontacts(matchingemailaddress:)
- TN2083, Daemons and Agents:
  https://developer.apple.com/library/archive/technotes/tn2083/_index.html
- Swift Forums, an Info.plist in a command-line tool (`-sectcreate __TEXT __info_plist`):
  https://forums.swift.org/t/swift-package-manager-use-of-info-plist-use-for-apps/6532
- A CLI, TCC and the embedded Info.plist (responsible process, `otool` check):
  https://steipete.me/posts/2025/applescript-cli-macos-complete-guide
- Microsoft Graph `calendar: getSchedule`, permissions:
  https://learn.microsoft.com/en-us/graph/api/calendar-getschedule
- Public and confidential client apps (MSAL):
  https://learn.microsoft.com/en-us/entra/identity-platform/msal-client-applications
- Convert a single-tenant app to multitenant, user and admin consent:
  https://learn.microsoft.com/en-us/entra/identity-platform/howto-convert-app-to-be-multi-tenant
- Google, OAuth 2.0 for iOS and desktop apps (public clients, PKCE, loopback):
  https://developers.google.com/identity/protocols/oauth2/native-app
- Google Cloud, verification requirements (sensitive and restricted scopes, security assessment):
  https://support.google.com/cloud/answer/13464321
