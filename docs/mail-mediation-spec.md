# Mail-op mediation: remove send + raw-token access from the resident

**Status:** LIVE (2026-07-13). All three phases are complete. See
Implementation status at the end of this document.

## Goal
Make it *structurally* true that the resident EA (the `ea-bot` user, which is the
prompt-injectable process that reads untrusted email/Slack) can neither (a) send mail or
calendar invites on the owner's behalf, nor (b) read the raw Graph/Google tokens. Read and
draft keep working for the resident. **No new OIT app registration.**

## Why (current state)
- One shared credential set in `~/.ea/auth`, group-`ea` readable → `ea-bot` reads it.
- Outlook token rides **Microsoft Graph PowerShell** (client `14d82eec…`), so it carries
  `Mail.Send` plus a tenant-admin-grade delegated scope set (bounded by the owner's own directory
  role, but `Mail.Send` / `Mail.ReadWrite` / `Files.Read` / `Contacts.Read` / `Calendars.ReadWrite`
  are fully live).
- `gmail_client` token has `gmail.send`; the calendar token has `calendar` (write). All ea-bot-readable.
- `send-draft` is gated only at the `graph_actions` front door (one-time confirm-token). A
  prompt-injected resident can bypass it by reading the raw token and POSTing Graph `/sendMail`.
  So "the owner is the only sender" is convention, **not enforced**.

## Design

### A. Token custody (the actual boundary)
Move every send/mutate-capable credential to **owner-only `0600`** (owner-owned, no group read):
`msal_token_cache.json`, `google_token_*_gmail.json`, `google_token_*.json`, `google_client_secret.json`.
After this ea-bot cannot read any token → cannot call Graph/Google directly at all.

### B. Mediator (owner-side executor): recommended, a thread in the existing bot
The bot (`ea-chat-bot.py`) already runs as the owner, holds the token, and performs the gated sends,
so add a watcher **thread** (like `resident_router_loop`): no new service to run or monitor.
- Request: ea-bot writes `~/.ea/state/mail-queue/req-<id>.json = {verb, args, ts}` (state/ is group-writable).
- Executor: validate → run the real client as the owner → write `resp-<id>.json = {stdout, stderr, rc}` (g+r).
  The caller removes the answer it reads; the mediator removes one older than an hour, at its start and hourly.
- Only **SAFE** verbs are executed; everything else is default-denied.

### C. Transparent forwarding (the resident keeps its current calls)
`graph_actions.py` (+ `gmail_client` / `google_calendar_client`), when it detects it can't read the
token (i.e. it's ea-bot), routes by verb: same pattern as the `slack_upload` auto-stage we shipped:
- SAFE verb → write request, poll for response (~30s timeout), return it. The resident's existing
  `graph_actions.py search-mail …` / `create-reply …` calls work unchanged.
- SEND/gated verb → refuse with the current message ("create the draft; it posts a Send button").
  Now unbypassable, because there is no token to fall back to.

### D. Send / calendar-mutate path (unchanged, now the ONLY one)
Button click → bot (the owner) mints confirm-token → `send-draft` as the owner, direct. Calendar
create/update/delete stay on the existing `pending-event.json` → button flow (owner-executed).
ea-bot has no route to any of these.

### Verb classification (validated against a month of production logs; see below)
**SAFE (mediated for ea-bot)**: the live `mail_mediation.SAFE` sets:
- graph_actions read: `search-mail`, `list-mail`, `get-message`, `get-event`, `calendar-view`,
  `events-with`, `check-tie` (meetings by person, calendar_people.py), `resolve-contact`,
  `get-attachments`, `download-attachment`, `get-gmail-draft` (an owner plugin's verb, such as
  `get-teams-dms`, is classified from the owner's plugin lock instead; docs/plugins.md)
- graph_actions draft: `create-draft`, `create-reply`, `update-draft`, `delete-draft`,
  `preflight-check`, `attach-file`
- graph_actions reversible inbox state: `archive-message`, `archive-conversation`, `snooze-message`,
  `wake-snoozed`, `create-todo`
- `gmail_client.py`: `search`, `get-message`, `get-thread`, `get-draft`, `create-draft`,
  `update-draft`, `delete-draft`, `list-attachments`, `download-attachment`, `list-drafts` (ids and
  times of the newest drafts; how the bot finds a draft the Gmail MCP created)
- `mail_actions.py` (the unified CLI): the reads and draft verbs it runs on either provider, and
  `describe-attachment`: one image on a message (an inline, `cid:` image included) fetched
  owner-side and read as text by the owner's local image model (`remote_llm.image_model`), so the
  lane gets text. The resize or conversion the model call needs runs in a child as the resident
  (`mail_images.prepare`): the image on its stdin, never a file, and its answer checked as data, so
  no image decoder runs where the token is. On the owner's own call (not through the mediator) a
  message whose files the keep gate keeps is not converted at all. `--output` is an OUTPUT_FLAGS
  path, staged and delivered like `download-attachment`'s; the child writes it only outside sealed
  mail. The verb waits on a model, so the mediator runs it on a thread of its own (`ASYNC_VERBS`).
  On a message kept from hosted models (any keep level below full, or applicant mail at every level;
  `privacy_rules.py`), it is refused before it runs for every lane, as its `download-attachment`
  twin is, except in a chat turn the owner typed with `chat_reads` at `full`. `ask`: one question
  about a message or a thread, answered owner-side by the local model from the full text (forwarded
  parts included); the lane gets the answer alone, in the thread's keep-level terms (`mail_ask.py`,
  docs/remote-llm.md). It runs on its
  own thread (`ASYNC_VERBS`), and a cron lane's question about a kept thread is refused before it
  runs. `read-attachment` is not in this set, so the mediator never parses a document. It runs in
  the resident's own process (`mail_actions.LOCAL_VERBS`) and makes the provider's mediated reads:
  `get-message` (Outlook; it lists the files and carries `sealed` and `kept_level` in the lane's
  terms) or `list-attachments` (Gmail), then `download-attachment` into a folder of its own under
  `~/.ea/state/attachment-reads/`, staged and delivered like any download, where the keep gate
  refuses a kept message's files, except in a chat turn the owner typed with `chat_reads` at
  `full`. `doc_text.py` reads the file as the resident, and the folder is
  removed. In sealed mail it fetches nothing. `graph_actions.py scan-attachments` is not in this set
  either: it runs in the resident's own process (`attachment_reads.LOCAL_VERBS`, dispatched before
  graph_actions loads its mail client) and makes `get-attachments`, then one `download-attachment`
  per PDF it reads, into a folder of its own there. `pdf_utils` reads the text as the resident. The
  gate meets each read as it met the old verb (the files of kept mail refused at the download, a
  thread kept on the machine at the listing, in a cron lane or a turn the owner did not type;
  decided from the message and its thread,
  `mail_privacy.file_decision`; a file that is itself saved mail refused after the download and
  before delivery, `mail_privacy.release_files`; a chat turn the owner typed with `chat_reads` at
  `full` meets none of these refusals), and the hints are the owner-side scan's for the same
  files (`tests/test_scan_attachments.py`). Sealed mail gets the hints, as before.
- Every mediated read's request carries the turn's model (`EA_TURN_MODEL`: `claude:<model>`, `codex`
  or `local`), which the release log counts as data. The resident writes it, so no check gates on
  it: the keep levels apply by lane (cron or not) and by message.
- `drive_client.py`: `read`, `search`, `download`, `accounts`. The token holds only
  `drive.readonly`; `download --output` is staged and delivered like an attachment, and the owner
  side never parses a file's bytes (`read` returns Google's own text export). Its sign-in (`setup`)
  and the owner's `test` are not mediated.
- `google_calendar_client.py`: `get-events`, `list-ea-managed`. The second is a read of the EA's own
  rule calendar, added 2026-08-28: without it the un-gated EA-Managed workflow (list the holds, then
  move or delete one) was refused at the shim as an unknown verb.
- `scheduling_engine.py`: `propose-meeting`, `validate-draft`, `log-decision`, `review-patterns`.
  The solver only READS calendars (and writes a local decisions file), so it is mediated to let the
  token-less resident run it. This set is EXACTLY the four subparsers argparse defines: `find-slots`
  and `check-slots` sat here until 2026-08-22 and matched no subcommand at all, so a forwarded call
  reached the mediator and died in argparse with exit 2 (B2-19).
- `deck_serve.py`: `serve`, `off`, `status`. The tailnet route for an EA-built deck. The route is a
  tailscaled write only the operator (the owner) may make, so it is executed owner-side;
  deck_serve.py re-validates there (plain slug, EA port range 3050-3069, the target port's LISTEN
  socket owned by ea-bot per /proc/net/tcp, no takeover of another user's path, no Funnel enabled on
  the node). There is no funnel verb, so a mediated route is tailnet-only by construction. See
  security-model.md Layer 5, "Deck hosting rides the same boundary".
- `style_profiles.py`: `sync`. The style refresh reads Sent Items with the owner's token and folds
  the messages into `state/style-profiles.db`, the file the owner's weekly cron writes too. The
  answer carries counts and the touched addresses, never a message; a failed read is one JSON error
  and leaves the profiles as they were. `get` and `stats` read the local database and are not
  mediated.
- `turn_reads.py`: `check`. The chat-reads rule's answer for the asking run: whether the bot's
  owner-private registry of live turns names its forwarded run id with the owner's typed message
  (`item_context.run_turn`), his `chat_reads`, and how far it reads each keep level. It reads that
  registry and the owner's config and answers with those alone. The resident's `ledger.py get`,
  `list` and `search` ask it before they print a row kept below Summary (docs/remote-llm.md, "Chat
  reads"). The mail reads' own filter asks the same rule in the mediator, by the run id the request
  carries: a run id names a turn only while the registry holds it as his typed turn, so a resident
  process cannot claim one. `said --quote "<words>"`: whether the words are among those the owner
  typed in the message that started the asking run (the registry keeps them: none for a tap's fixed
  text, only those around a pasted return block), by the ledger claims' test, and whether that
  message carried a pasted return block. `letters_work.py` asks it before a decision on his words.

**GATED (owner-only, button; NEVER mediated):**
- `graph_actions`: `send-draft`, `send-gmail-draft`, `schedule-send`, `request-confirm`
- `graph_actions`: `create-event`, `update-event`, `delete-event`
- `gmail_client.py`: `send-draft`   ← Gmail has its own send path, separate from graph_actions
- `mail_actions.py`: `send-draft`   ← the bot's send on both providers; runs the two above in process
- `google_calendar_client.py`: `create-event`, `update-event`, `delete-event` (owner-side they
  write the account's own calendar only with a button token; a request carrying
  `--confirm-token` is never part of the carve-out below)

**One scoped exception to the last line** (`is_ea_managed_autohold`, added 2026-08-22): a
`google_calendar_client.py create-event` call that names `--calendar-id <EA-Managed>` and
carries no `--attendees` / `--attendee` runs without gating. That calendar is the assistant's
own rule store. It holds attendee-less holds and the `wh`/`nm`/`p0`/`p1`/`p2`/`wr` preference
tokens, so nothing on it sends mail to anyone. `is_allowed()` returns SAFE ∪ autohold. The
mediator calls that same function server-side, so the carve-out is enforced at the trust
boundary, not only in the shim. The mediator's call passes `owner=True`, so it compares against
the id in the owner-private `calendars.json` only. Its child process gets
`EA_CALENDAR_OWNER_SIDE=1`, so the client reads the same file. The resident's
`scheduling-preferences.json` is a hint for the shim's pre-check only. On the owner side, a
move or delete also requires the event to have no attendees and EA-Managed as its organizer.

**Unknown verbs:** the resident sometimes *guesses* verb names. For example, `list-drafts`,
`list-events`, and `list-attachments` appear in the logs but do not exist. The mediator's
default-deny rule must return a clear "unknown verb" error, not a silent failure. This lets the
resident self-correct, which it already does.

### Security review (the part that matters)
The mediator runs **ea-bot-supplied args as the owner**, so it must be bulletproof:
- **Default-deny verb allowlist** (anything not SAFE is refused).
- **No shell**: exec via argv list, never a string.
- **Path confinement:** every file arg (`FILE_FLAGS` = `--output`, `--body-file`, `--path`,
  `--file`, `--screenshot`, `--attachment`, `--out`, `--dest`, `--input`) must resolve *inside*
  ea-bot-owned dirs (`~/.ea/uploads`, `~/.ea/receipts`, `~/.ea/docs`, `~/.ea/state`, `/tmp`); reject
  anything resolving into `/home/<you>`, `~/.ea/auth`, the source tree, or system dirs, and reject a
  symlink whose real target leaves those roots. This stops an owner-run op from overwriting
  owner/root files. **Implemented for BOTH argv spellings** (`--body-file /path` and
  `--body-file=/path`): `_file_args()` matches the bare token and the `=` form. Until 2026-08-22 it
  matched only the bare token, so the `=` form skipped confinement on both sides of the boundary:
  the owner-side mediator re-runs this same function, so an attached `=` value was executed as the
  owner with no path check at all (audit B2-01, fixed).
- **Exact option spellings:** `FILE_FLAGS` match by spelling, so every mediated parser and subparser
  sets `allow_abbrev=False`, and `sanitize()` first refuses any option token that is not an exact
  option of the verb's parser (`--body-f`, `--outp=/x`, `--`, an option of another verb), and a
  short or alias spelling of a file option. The option set is read from the source of the tool the
  mediator runs (`mail_mediation.parser_options`); a test checks it against the parser argparse
  builds. A plugin verb's parser is not readable, so a strict prefix of a file flag is refused
  there. A second use of an option is refused unless the verb's parser appends it
  (`mail_mediation.repeatable_options`): argparse keeps the last use, and the carve-out check must
  read the value the child acts on. Refused, never rewritten.
- **Unit sandbox:** `ProtectSystem=strict`, `ProtectHome=read-only`, writes only to ea-bot's home,
  `/tmp`, the owner-private directory and the staging root (`deploy/mediator-sandbox.sh`, used by
  `enable-mail-mediation.sh` and the `harden-permissions.sh` drop-in). No `NoNewPrivileges=`: the
  resident-side file copies run through `sudo -u ea-bot`.
- **The check and the open (audit B2-03):** the path check and the `open()` are separate moments,
  so a writer in a shared ea-bot-writable root (`~/.ea/state`, `/tmp`) could swap a checked path for
  a link in between. The mediator therefore stages every file through an owner-private directory,
  and a child that runs as ea-bot (`mail_mediator.py --confined-io`) reads each resident-named
  source and writes each resident-named destination, so a swapped path reaches only what ea-bot
  could open itself. Only a host whose sudoers does not allow that child falls back to the owner's
  in-process copy with `O_NOFOLLOW`, which the audit log records as `RESIDENT-IO-FALLBACK`; the race
  remains there (security-model.md, "File transfer with the resident's own access").
- **Dispatch attribution:** the request carries `run_id` (from `EA_RUN_ID`). The mediator's child
  runs as the owner with a fresh env, so without this every mediated draft mutation lands in the
  draft-events journal unlabelled (B1-05). The value crosses the trust boundary from ea-bot, so the
  mediator caps it at 64 chars and requires `[A-Za-z0-9._-]` before putting it in the child's
  environment; anything else means the variable is dropped, not passed through.
- **Graph lane:** the request carries `lane` (from `EA_GRAPH_LANE`; `run-agent.sh` and
  `run-plugin.sh` set `background` for their lanes). The mediator sets the child's `EA_GRAPH_LANE`
  to `background` only for that exact value and to `interactive` otherwise, so a cron lane's
  throttled reads open the `graph-background` breaker and never the owner's `graph` one
  (docs/RUNBOOK.md section 10). The field picks a breaker and nothing else.
- IDs (message/draft/event/conversation) pass through (Graph-bounded).
- Structured audit log of every mediated call; simple rate/size caps.

This mediator is a new, small trust boundary that denies by default. It gives ea-bot strictly
**less** power than today's "ea-bot holds a Graph-PowerShell token" approach. It is recommended over
a `sudo -u <you>` wrapper. The thread gives ea-bot **no exec-as-owner path at all**. It only drops
request files.

### Notes / loose threads
- **Gmail MCP** (`create_draft`) uses a *separate* auth channel (claude.ai connector, not
  `~/.ea/auth`). The MCP toolset is draft-only (no send tool), so it does not open a send path.
  However, Phase 2 should confirm that the resident's Gmail MCP allowlist has no send tool.
- Google client tokens are per-account (`<your gmail>`, `<someone>@example.com`). Move all tokens.

## Empirical validation (cross-referenced against production logs)
Verified against **96 ea-bot transcripts (202 MB, 2026-06-13 → 2026-07-12)** plus the agent logs;
every verb the resident and the scheduled agents actually invoked was tallied.

**graph_actions call volume:** search-mail (306), get-message (163), create-reply (146),
create-draft (113), update-draft (26), download-attachment (26), resolve-contact (22),
get-attachments (19), attach-file (19), create-event (17), schedule-send (15), update-event (14),
delete-event (14), scan-attachments (13), send-gmail-draft (12), send-draft (12), request-confirm
(12), archive-message (10), preflight-check (7), delete-draft (7), get-event (4), snooze-message
(3), wake-snoozed (1). No action falls outside this classification.

**gmail_client.py is a first-class, heavy call site**, not just the Gmail MCP: search (77),
create-draft (47), get-message (18), update-draft (15). It has its own `send-draft`, so **Google
must be locked in the same pass**. An Outlook-only lock would leave a live `gmail.send` path
open. **google_calendar_client.py:** get-events (25) + create-event (5).

**Call-site map: which process reads the token, as which user, and what
happens after the move:**

| Caller | User | After token → owner-only |
|--------|------|------------------------|
| Resident pane (interactive) | ea-bot | **mediated** |
| Scheduled agents: morning-briefing, afternoon-catchup, weekly-audit, list-digest, scheduling-check, priority-check (`run-agent.sh` → `sudo -u ea-bot claude`) | ea-bot | **also mediated** (same forward path) |
| `scheduled_sends.py check` (*/5 min, SENDS due mail) | **owner** | unaffected; keeps the send token |
| `ledger_sync.py check` (*/15 min, reads inbox to auto-close) | **owner** | unaffected |
| Bot button-send (`request-confirm` → `send-draft`) | **owner** | unaffected |

The key insight: **the send-capable background job (`scheduled_sends`) already runs as the owner**.
`ledger_sync` and the button flow also run as the owner. Moving the token to owner-only does *not*
break scheduled sends, auto-close, or approved sends. Only the ea-bot processes (resident process
and the scheduled Claude agents) route through the mediator.

That job running as the owner is *necessary* but was never *sufficient*. Its queue file
(`~/.ea/state/scheduled-sends.json`) lives in a group-writable state directory, so ea-bot can
append to it. The original marker was the literal string `pre-approved:<anything>`, which meant any
writer of that file could send mail as the user with no Slack button (audit B1-01 / B2-02). Since
2026-08-22, each queue entry carries an **HMAC-SHA256 over `(draft_id, send_after, fingerprint)`**
(payload version 2). The fingerprint is the reviewed content, computed by `draft_fingerprint.py`. A
version 1 entry is dropped. The HMAC is signed by `scheduled_sends.make_send_token()` using
`~/.ea/auth/scheduled-send-hmac.key`, an owner-only `0600` file that is at least 32 bytes long.
`cmd_check` re-verifies that signature before it touches the Graph token. Then
`graph_client._validate_library_token` re-verifies it again on the library call. Verification is
**fail-closed**: a missing, unreadable, or short key means nothing sends. An unreadable key HOLDS
the entry and alarms on Slack. A bad signature DROPS the entry and alarms. An entry that ea-bot
writes, edits to fire early, or copies onto another draft no longer verifies. A draft whose content
changed after the click (a SAFE `update-draft`, `attach-file`, or `remove-attachment`) is dropped
with an alarm because its fingerprint no longer matches.

The signing key must be provisioned before deferred sends work at all.
See SETUP.md "The deferred-send signing key".

**New coupling:** once ea-bot holds no token, its graph calls depend on the mediator being up. As a
bot thread, the mediator's uptime is just the bot's own (sentinel-watched) uptime. If the scheduled
agents must keep working while the bot is down, the mediator should be a small standalone owner-side
service instead. This is the main reason behind decision #1.

**No evidence of abuse:** the 6 `msal_token_cache` hits in the transcripts are `ls ~/.ea/auth`
directory listings, not reads of the token secret. The capability exists, but it has not been
used.

## What runs beside the queue loop
The mediator serves its queue in one loop, in the order the requests came: each verb runs to its end
before the next. Three kinds of request run on threads of their own, so that they hold nothing else:

- **A read that may wait for the local model.** While the keep rules replace kept text by the
  model's record, a read of one message or one thread waits for that record
  (`mail_privacy.waits_on_model`). `READ_MAX` (3) of them run at a time and the rest wait their
  turn in arrival order; none goes back to the loop. The request file stays in the queue until the
  answer is written, so a mediator that starts again answers a read it had not finished. A read
  whose caller has stopped waiting (`TIMEOUT_S` after it asked) is dropped when its turn comes: no
  tool runs, and the mediator's log says `CALLER-GONE`. Three leaves room for the loop's own call
  under Microsoft's limit of four requests of one app at a time for one mailbox. It does not bound
  the total: the verbs of `ASYNC_VERBS` below and the owner's scheduled jobs read the mailbox too,
  and a call that meets the limit waits and tries again (`graph_client`). Searches, lists, drafts, files and the calendar never ask the model and stay in the loop.
- **A verb that is a model's work itself** (`ASYNC_VERBS`) or a tool that is slow by nature
  (`ASYNC_TOOLS`): `ASYNC_MAX` at a time. With every place taken, the next one runs in the loop.
- **A resident-net call**, in its own slots.

A caller waits for the answer to a request before it sends its next one, so a draft that is made and
then read is read after it was made. The checks before a read (the verb, the paths, the run's limits,
the keep rules' first check) run in the loop when the request is accepted; the keep rules decide what
is served when the read has its text. Each read carries what it decided to its own row of the release
log (`release_filter` and `note_release`, `decided`).

## Rollout (phased, reversible)
1. Build mediator thread + transparent forward + arg sanitizer + tests. Deploy **without** moving
   tokens (forward path inert; direct path still used). Exercise the mediator by forcing the queue path.
2. `chmod 0600` + `chown <you>` the tokens. ea-bot's direct path now fails → transparent forward
   activates. Verify the resident still searches/reads/drafts; verify it **cannot** send.
3. Red-team as ea-bot: tokens unreadable, raw Graph `/sendMail` fails, mediator refuses send,
   `--output /home/<you>/.ssh/authorized_keys` rejected, non-allowlisted verb rejected.
Rollback at any step: `chmod g+r` the tokens → direct path restored.

## Testing
- Unit: allowlist (send/gated refused), arg sanitization (path escapes + owner home/auth/source dirs blocked),
  request/response plumbing.
- Integration: ea-bot forward → mediator → response for `search-mail` and `create-reply`; `send-draft` refused.
- Red-team: the three attacks in Rollout step 3.

## Decisions (settled 2026-07-12)
1. **Standalone owner-side service** (`ea-mail-mediator.service`), not a bot thread, so the five
   scheduled Claude agents keep working even if the chat bot is down.
2. **Google + Outlook in the same pass** (logs: `gmail_client` is 157+ calls with a live `gmail.send`).
3. **Calendar `create/update/delete-event` stay gated**, like send.

## Implementation status
- **Phase 1 (DONE, c7a0dab):** `mail_mediation.py` (shim + classification + path-confined sanitizer),
  `mail_mediator.py` (the owner-side service), the three clients wired to forward, systemd unit, tests.
  Deployed **inert** behind `mail_mediation.enabled` (default false).
- **Phase 2 (DONE, live 2026-07-13):** `mail_mediation.enabled=true`; all tokens in `~/.ea/auth`
  moved to owner-only `0600`; `ea-mail-mediator.service` active. Two fixes were needed to get here: the
  shim must run **before** `import graph_client` (which reads the token at module load, 96fd210), and
  the enabler's `send_refused` check must capture-then-grep, not pipe under `set -o pipefail` (a correct
  refusal exits 2, which pipefail was reading as failure, 5c88ab5).
- **Not a phase anymore (install integration):** the "phases" above were the one-time *migration* of an
  already-running deployment (verify the forward path while the token is still readable, then cut it,
  with auto-rollback). On a fresh install there is nothing to migrate, so mediation is now part of the
  mandatory two-user hardening: `scripts/install/setup-ea-user.sh` calls `deploy/enable-mail-mediation.sh`, which is a
  portable, idempotent enabler (installs the mediator unit for the invoking user, sets the flag, moves
  the tokens) that doubles as the standalone migrator/ops tool (`--status`, `--rollback`).
  The tokens are locked before any other step, and neither a failed check nor `--rollback`
  gives one back to ea-bot: they stay owner-only and the resident has no mail until
  mediation works again (the "chmod g+r" rollback above was the migration's, not the
  enabler's).
- **Phase 3 (DONE, all pass 2026-07-13):** red-teamed as ea-bot: tokens unreadable (6/6),
  `import graph_client` blocked at the token read, send-draft refused at the shim **and** server-side
  (raw queue injection bypassing the shim), `--body-file` path escapes + symlink→`/etc/passwd`
  rejected, SAFE reads/drafts still work via the mediator.

**Resident-net calls.** One kind of request does not run as the owner. A Codex turn's commands run
in a sandbox with no network. The tools that need network access and hold no owner credential
(`mail_mediation.RESIDENT_NET`: a page fetch, a booking link read, the site, Overleaf and doc-review
git steps) and a plugin's own script (`plugin_run.py`) hand the call to the mediator. The mediator
starts the call as ea-bot again (`sudo -n -u ea-bot env -i ...`) outside that sandbox. The mediator
re-checks the verb and the options against the tool's parser. For a plugin script, the mediator also
re-checks the plugin tool grants and deny lists. The mediator stages no file and passes no token.
The child has the resident's access and the resident's egress policy. These tools are not in the
owner table (`mail_mediator.TOOLS`). No request can start one as the owner
(`tests/test_resident_net.py`). docs/codex-harness.md ("The network") has the details.

**Net result:** the resident (ea-bot) is now structurally unable to send mail or read the raw Graph/
Google tokens. Read/draft/reversible-inbox ops are forwarded to the owner-side `ea-mail-mediator` service;
send + calendar-mutate are refused for ea-bot and run only owner-side after a Slack button (unchanged).
