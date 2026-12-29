# EA System Runbook

Operational procedures for known failure modes. One section per incident
class: symptom → diagnosis → fix → how the system now detects it.
Per-occurrence notes go in `docs/_local/incidents/<date>-<slug>.md`
(gitignored); this file holds the durable playbooks.

The health check, also called the sentinel (`preprocessor/sentinel.py
check`), is the primary detector for all of these. Each install runs it
every 10 minutes, as the owner. On a Linux or Mac host the line is in your
crontab. In Docker the scheduler container runs it. `python3
preprocessor/sentinel.py status` prints all checks on demand and sends no
alert.

- **An install from before this line.** An hourly update does not change
  the crontab. Run `./scripts/install/setup.sh --install-cron` once. If you
  keep a `~/crontab.master`, then also run `crontab -l > ~/crontab.master`,
  or `crontab_drift` alerts. The doctor's `crontab: health check` row warns
  until the line is there. In Docker the line arrives when the scheduler
  container starts on the new image.
- **A line of your own.** If your crontab (in Docker, `crontab.extra`)
  already runs `sentinel.py check`, setup keeps your line and writes no
  second one. A `@reboot` line does not count, because it runs the check
  only once.
- **What does not apply.** Each check asks what this computer has: systemd,
  launchd or the containers. A check with nothing to look at says "check
  does not apply" and gives no alert.
- **The first day.** For 26 hours, a new install gives no alert for a
  sign-in that is not made yet or for a run that failed.
- **Where an alert goes.** It goes to the health channel, or to the status
  light on the web chat. A stopped bot also goes to your phone push, if you
  set one up ([SETUP.md](SETUP.md)). With no chat and no push, the alert is
  only in `~/.ea-private/logs/sentinel.log` and in `sentinel.py status`.
- **What an alert says.** For each problem, a title comes first, with the
  status light's sentence where it has one. The line under them has the
  technical detail and, where one command repairs it, that command.
- **How often.** The same problem gives one alert a day, and a different
  problem alerts at once. An alert that reached nobody is tried again on the
  next runs, then once an hour.
- **When it is well again.** The status light shows it on the next run. The
  one message that all is well comes an hour and a half after the last
  problem ended. A problem that is back within that time is the same one.
- **A Claude sign-in that Anthropic refuses.** It lasts until you sign in
  again, from the chat or at the computer, or until a run of the assistant's
  Claude answers. An answer from Codex or from a local model does not count.
- **A lost Claude sign-in that no work needs.** Where nothing is set to the
  assistant's Claude, it gives no alert. The status light keeps a warning.
- **A check with no answer.** It ends no problem: the last answer stands
  until the check gets a new one.
- **A missed report.** It counts as missed until the next one posts. If the
  computer was off or asleep when the report was due, the alert says so. A
  report that was due while you had paused Tacitus is not missed.

---

## 1. Bot dead after reboot (2026-06-09)

**Symptom:** The #ai-assistant channel has no responses. No bot
process is running. Briefings may still post, because cron runs
independently of the bot.

**Diagnosis:**
```bash
systemctl status ea-chat-bot          # system unit: the live one
pgrep -af ea-chat-bot.py              # expect exactly ONE process
```

In Docker, run `docker compose ps bot`. On a Mac, run
`sudo launchctl print system/<label>`; the alert names the label.

**Fix:** the alert names the command for this computer. On Linux:
```bash
sudo systemctl start ea-chat-bot
systemctl is-enabled ea-chat-bot      # must be 'enabled' to survive reboot
sudo systemctl enable ea-chat-bot     # if not
```

**Detection:** The sentinel checks both `service_active` and
`service_enabled`. The enabled check catches the problem *before* the
next reboot. In Docker, the sentinel asks the bot's web chat, and
`service_enabled` does not apply. A Docker install that uses only Slack
has no web chat to ask. There the bot writes the time to
`~/.ea-private/bot-alive` every minute, and the sentinel alerts when that
time is more than 15 minutes old, or when the bot has written none. A new
install has its first 26 hours to write one.

**Root cause history:** After a reboot, the service was found dead and
disabled. Nothing was watching it. The internal watchdog only protects
a process that is already running. It cannot start a stopped unit.

---

## 2. Duplicate bot / stale-code orphan (the double-reply class)

**Symptom:** Inconsistent replies. Some messages are handled with
OLD behavior. Messages may be double-processed or silently
swallowed. Slack Socket Mode distributes events across all connected
consumers in round-robin fashion. A second bot process therefore
steals a share of the traffic.

**Diagnosis:**
```bash
pgrep -af ea-chat-bot.py              # more than one => duplicate
systemctl --user is-active ea-chat-bot  # must NOT be active
systemctl show -p MainPID --value ea-chat-bot  # the legitimate PID
```

**Fix:** Kill every ea-chat-bot.py PID that is not the system unit's
MainPID. If a user-level unit file reappears at
`~/.config/systemd/user/ea-chat-bot.service`, delete it and run
`systemctl --user daemon-reload`. The ONLY unit is the system one.

**Detection:** The sentinel check `no_duplicate_bot` detects this
condition. The deploy hook's orphan reaper (post-commit) kills
non-MainPID bot processes after each deploy.

**Root cause history:** The deploy hook used to restart the *user*
unit. This started a duplicate consumer. The reaper then killed the
system unit's process because it keyed MainPID off the wrong unit.
Fixed 2026-06-09 (commit 731fe60): the hook now targets the system
unit via a narrow sudoers grant (`/etc/sudoers.d/ea-chat-bot`,
restart-only).

**Unit name:** The bot runs as `ea-chat-bot.service`. It was previously named `ea-slack-bot` when
Slack was the only chat front end. On a host whose unit still carries the old name, run
`sudo bash deploy/rename-chat-bot.sh` to move the unit, its drop-in, and the sudoers grant over in
one restart. Until the rename is done, the deploy hook and the sentinel fall back to the old unit
name. The tree no longer carries an `ea-slack-bot.py` shim. A unit whose ExecStart still names that
script needs the rename first.

---

## 3. Zombie websocket (bot alive, hears nothing)

**Symptom:** The bot process is running and the service is active,
but the bot does not react to Slack messages. Logs show no RAW
message events while messages are being sent.

**Diagnosis:**
```bash
tail -50 ~/.ea-private/logs/chat-bot.log      # (slack-bot.log on an older install) look for reconnect loops / silence
journalctl -u ea-chat-bot --since "1 hour ago" | tail -30
```

**Fix:** Run `sudo systemctl restart ea-chat-bot`. This is the only
verb granted in sudoers. The watchdog should have restarted the service
automatically. If it did not, capture the log tail into an incident
note before restarting.

**Detection:** A watchdog thread inside the bot runs `auth_test` every
5 minutes. It enforces a hard 30-second timeout, which has been in
place since 2026-06-09. Before that date, a hung socket could hang the
watchdog itself. The watchdog exits the process on failure. Systemd
`Restart=always` then revives the process.

---

## 4. Briefing ran but never reached the chat

**Symptom:** The morning briefing does not appear in the channel. The
agent log says the run completed.

**Diagnosis:** > **Where logs live.** Logs written only by owner
processes (the bot's crons, agents, plugins, sentinel, the mediator)
are in `~/.ea-private/logs`. These logs are owner-private, and ea-bot
cannot reach them. Logs that an ea-bot process writes stay in
`~/.ea/logs` (`fetch-url.log`, `missed-closures.log`). See
docs/security-model.md, "Owner services off the ea-bot tree". See
docs/SETUP.md, "Logs", for each log's bound.

```bash
cat ~/.ea/state/agent-post-success.json   # marker written only on real post
cat ~/.ea/state/agent-last-run.json       # 4AM-local gate record (= ran)
ls -t ~/.ea-private/logs/morning-briefing-*.log | head -1 | xargs tail -30
cat ~/.ea/state/deferred-posts.json       # quiet-hours queue stuck?
```
`last-run` has today but `post-success` doesn't → the Slack post failed
(webhook outage, validation failure). Neither has today → cron or the
4AM-local gate never fired.

**Fix:** Re-run by hand:
`/home/<you>/ea-system/run-agent.sh morning-briefing`. If
the deferred queue is stuck, flush it:
`python3 preprocessor/quiet_hours.py flush --force`.

**Detection:** The sentinel checks `briefing_posted`,
`afternoon_posted`, and `weekly_audit`. These are post markers that
distinguish between a run completing and a message being posted. The
sentinel also checks `deferred_queue` and `recent_failures`.

---

## 5. Cron silently dead / crontab drift

**Symptom:** Everything stops at once: briefings, ledger sync, and the
sentinel itself if cron is fully dead.

**Diagnosis:**
```bash
ls -l ~/.ea-private/logs/ledger-sync.log   # mtime is the 15-min heartbeat
diff <(crontab -l) $HOME/crontab.master
systemctl status cron
```

**Fix:** Run `crontab $HOME/crontab.master` to reinstall the master
crontab. Edit the master file directly. Never use `crontab -e`. The
sentinel flags drift in either direction.

**Detection:** The sentinel checks `cron_heartbeat` (the mtime of
ledger-sync) and `crontab_drift`. If cron itself is dead, the sentinel
does not run either. In that case, the failure surfaces as total
silence. The daily rhythm of briefings serves as the human-level
backstop.

---

## 6. Calendar source silently empty

**Symptom:** Scheduling proposals conflict with real meetings. Events
from a Google account are missing from availability.

**Diagnosis:** Check `calendar_fetch_errors` in
`~/.ea/state/briefing-latest.json`. Re-run `python3
preprocessor/google_calendar_client.py get-events --email
<acct> --start <iso> --end <iso>` and look for auth errors.

**Fix:** refresh the account token (see docs/AUTHENTICATION.md).

**Detection:** `calendar_fetch_errors` is populated by
google_calendar_client/preprocess and the briefing skills MUST lead
with a `:warning:` when it is non-empty (since 2026-06-09; before
that, a dead account read as "completely free").

---

## 7. Resident pane stalled or down (2026-06-10)

**Symptom:** Slack messages are answered slowly, or with ":hourglass:
still working / needs attention". Alternatively, replies come from the
per-thread fallback lane, which means the footer lacks
`_EA resident:`.

**Diagnosis:**
```bash
bash scripts/ea-resident-pane.sh status   # healthy / down
~/attach-ea.sh                            # look at the live session
python3 preprocessor/resident_bridge.py status
```
Things you may find in the pane:
- *Bypass Permissions acceptance dialog* (fresh ea-bot config): select
  "Yes, I accept". The `ensure` command pre-seeds this setting, but
  version changes can re-prompt.
- *Text stranded in the input box* (paste/submit race): press Enter.
  The bridge has a submit-verify guard, but a human nudge never hurts.
- *Claude exited* (auth, update, crash): the window shows the exit
  message for 30s, then the session dies.

**Fix:**
```bash
bash scripts/ea-resident-pane.sh ensure   # respawns, RESUMES same conversation
bash scripts/ea-resident-pane.sh rotate   # nuclear: fresh conversation
```
Dispatches automatically fall back to the per-thread session lane
while the pane is down. Messages are never lost, but they lose the
shared-conversation context until the pane returns.

**Detection:** sentinel check `resident_pane`; bot logs
"Resident bridge unavailable, falling back".

**Root cause history:** 2026-06-10: a tool permission prompt
(`Bash(date)`, not allowlisted) froze the lane 7 minutes with nobody
at the keyboard → pane now runs `--dangerously-skip-permissions` (see
security-model.md "Resident Pane"); same day, a paste landed after its
Enter keystroke, stranding the message unsubmitted in the input box →
send() now verifies the input box emptied and re-submits.

---

## 8. Calendar reconciler states (2026-08-04)

The protection reconciler (`preprocessor/calendar_reconciler.py`, cron
`7,37 * * * *`, log `~/.ea/logs/calendar-reconciler.log`) mirrors
standing attendee-less commitments onto EA-Managed as `p0 [auto]` holds.

Diagnose with a dry-run (writes nothing, prints the full plan):

```bash
python3 preprocessor/calendar_reconciler.py
```

| Report state | Meaning | Action |
|---|---|---|
| `plan: []` | in sync | none; healthy steady state |
| `unreliable_sources: [...]` | a source fetch failed; that source's mirrors are frozen, not removed | fix auth/mediation for the named source; freezing is the designed response to an outage |
| `op: release` | user deleted a mirror; being logged as permanent | none; to re-protect later, delete the `released` entry for that source_key from `scheduling-decisions.json` |
| `op: instance_gap` | a cancelled source occurrence was restored; Google cannot resurrect a cancelled mirror instance | if protection for that date matters, delete the whole mirror and let the next run recreate the series clean (then re-cancel the release that logs) |
| retime planned every run | recurrence comparison regression (Google rewrites stored RRULEs) | fixed via `_rrule_signature`; if it recurs, compare the two RRULE strings in the plan output |

The reconciler never touches events that do not have `[auto]` in the
title. Its Slack summary posts to the personal channel and respects
quiet hours. An overnight change surfaces with the morning digest.

---

## 9. Chat frontend switch and rollback

The chat platform is set by `chat.frontend` in the chat block. The bot
reads this value from the owner-private `~/.ea-private/chat.json`. Valid
values are `"web"` (the web chat, self-hosted and recommended) and
`"slack"`. An install with no `chat` block runs Slack. Any other value
stops the bot at start
(`unknown chat frontend ...; expected one of slack, memory, web`). The
doctor's `chat: frontend` row fails until the block names `web` or
`slack`.

**Switch to the web chat:** set `"frontend": "web"` and add the `web`
block from SETUP.md "Web chat" (step 1) in `~/.ea-private/chat.json`.
Add the `tailscale serve` line from step 2. Then run
`sudo systemctl restart ea-chat-bot` (the unit name stays). The log
shows `web chat serving on 127.0.0.1:8470/chat/`. To try the web chat
beside Slack first, keep `"frontend": "slack"` and add
`"shadow": "web"` (SETUP.md "Beside Slack (shadow mode)").

**Rollback:** set `"frontend": "slack"` and restart. The Slack tokens
and `EA_SLACK_*` lines are untouched by a switch, so this is the whole
rollback. The web chat's store stays in the private directory for a
later switch back. Code rollback is separate (`git revert <sha>`, the
hook redeploys).

**Symptom: no bot reply after a switch.** The service is active but a
message in the web chat gets no reaction and no reply. Check in this
order:

1. **Startup line.**
   ```bash
   journalctl -u ea-chat-bot -n 60 --no-pager | grep -E 'web chat|Error|Traceback'
   ```
   No `web chat serving on ...` line means the web chat did not start.
   `web chat: not serving: <why>` names the cause: a chat block read
   from `ea-config.json` instead of `chat.json`, or a store or pairing
   token in the resident's tree. A `ChatError` names any other cause.
   Check that the JSON parses:
   `python3 -m json.tool ~/.ea-private/chat.json`.
2. **The address.** The `--https` port of `tailscale serve` must be the
   port in `public_url` (SETUP.md "Web chat", step 2). `tailscale serve
   status` lists what is published.
3. **The sign-in.** A 401 means the request carried neither your
   Tailscale login (`tailscale_login` must match `tailscale whois`) nor
   the pairing cookie. Pair the browser with the token once (SETUP.md
   "Web chat", step 4).

**Detection:** the in-bot watchdog calls the frontend's `ping()` every
5 minutes and exits on failure. Systemd restarts the bot.
`ea-doctor.py` checks the secrets for the configured frontend (the two
Slack tokens) and the web chat's settings, sign-in, store and backup
(its `web chat:` rows).

---

## 10. Microsoft throttles the mailbox (Graph HTTP 429)

**Symptom:** cron logs (`mail-tagger.log`, `ledger-sync.log`,
`admissions-filter.log`, `mail-privacy.log`) show `Graph API HTTP 429
(attempt N/6)` lines; the sentinel reports `circuit breaker OPEN:
graph-background`; a mail request in chat answers "Microsoft is limiting
mail access right now. Try again in a few minutes."

**How the system responds:** every Graph read retries a 429 on Graph's
`Retry-After`. Calls that spend their retries count toward a circuit
breaker (`preprocessor/retry_policy.py`, state in
`~/.ea/state/circuit-breakers.json`: 3 failures open it for 300 s), one
per lane:

| Lane | Breaker key | Callers | While open |
|---|---|---|---|
| interactive | `graph` | `graph_actions.py`, `scheduling_engine.py` and `email_writer.py` run from a chat turn, the mediator's SAFE ops, the chat bot's own tool runs | each call makes one attempt (the probe): success closes the breaker, failure re-opens it |
| background | `graph-background` | every cron tick and agent lane: `run-agent.sh` (preprocess, the briefing lanes), `run-plugin.sh`, `mail_tagger`, `ledger_sync`, `closure_scrubber`, `calendar_reconciler`, `admissions_filter`, `mail_privacy`, `mail_gate`, and any other importer of `graph_client` | calls fail fast with `CircuitOpen` |

The lane comes from the caller. The caller sets it with
`graph_get(..., lane=)`. If no lane is set, the system reads
`EA_GRAPH_LANE`. A cron script sets `EA_GRAPH_LANE` to `background`.
CLIs that a chat turn runs default to `interactive`. If neither is set,
the lane is `background`. A mediated request carries the caller's
`EA_GRAPH_LANE` in its `lane` field. The mediator runs the child in
`background` only when the request asks for it. A background failure
never opens the interactive breaker. This means the person's own
requests keep working while the scheduled ticks are throttled.

An interactive call also stops retrying once its next wait would take it past 45 s from its first
attempt. The mediator ends its child at 120 s. A throttled `graph_actions` verb exits with code 75
and prints one plain line on stderr, which the EA passes on. A `scheduling_engine.py` verb exits 75
the same way when Graph stayed throttled or down (HTTP 502, 503 or 504, a timeout, or no connection)
through a call's retries. The message is: "Outlook did not answer (Microsoft returned HTTP 504). Run
the same command again in a minute." Microsoft's 504 responses come in bursts of a few minutes. A
run after the burst succeeds.

The mail tagger and `ledger_sync check` back off further. A tick that met
a 429 makes the job skip its next 3 ticks. The backoff state is in
`~/.ea/state/tick-backoff.json`. The job logs one line per skip.

### The ledger sync's reads

`ledger_sync check` reads the mailbox in one of three modes. The
owner sets the mode with the `reads` setting in
`~/.ea-private/ledger-sync.json`:

| `reads` | Requests a run | What decides |
|---|---|---|
| `per-row` | about 1.3 a candidate row (its message, and its thread when the id is gone) | each row's own read |
| `shadow` (default) | `per-row`'s, and 2 more | each row's own read; the listing's plan is compared with it |
| `listing` | 2 (the inbox's count and its one-page listing), and the rows an answer can change | the listing, with every row read once a day |

`python3 /opt/ea-system/preprocessor/ledger_sync.py reads` prints the
current setting, the last seven days of data (runs, runs compared, the
plan's listed, skipped and read rows, disagreements, runs whose listing
could not be used, and each mode's requests on the compared runs), and
the last disagreements by row id. The first run of a week also reports
how many disagreements there were the previous week.

- A disagreement names a row whose listing answer differed from its own
  read. This means either a listed row was not found in the inbox by the
  read, or a skipped row was found in the inbox or changed by the read. An
  occasional disagreement is a move made between the run's reads and its
  listing. Several disagreements, or one a day on the same row, mean the
  listing misses something. Keep `shadow` and look at that row's mail.
- A run whose listing cannot be used (its length is not the folder's count,
  an id is listed twice, or the listing failed) reads every row. It costs
  the same as `per-row` and decides the same way.
- After a few days with no disagreement, switch to listing mode:
  `python3 /opt/ea-system/preprocessor/ledger_sync.py reads --set listing`.
  `--set shadow` or `--set per-row` switches back at once. The next run
  reads the new setting.

The closure scrubber's hourly check bounds its own reads
(`closure_scrubber.read_graph`). It reads Sent Items, the inbox and the
archive for 14 days. It reads the calendar from the earliest open
scheduling row (7 days back at most) to 14 days ahead. Each read requests
only the fields its signals use and has a cap on pages. The run has a
240-second limit and one retry ladder. After a call has retried, a later
failure ends the reads. The run logs one `Graph reads ended early` line
and scrubs with whatever it read.

**Diagnosis:** each call that meets a 429 logs one warning with Graph's
`Retry-After` and the first 200 characters of its answer. The answer
names the limit (`ApplicationThrottled`, `MailboxConcurrency`):

```bash
grep -h "WARNING: Graph HTTP 429" ~/.ea-private/logs/*.log | tail
tail ~/.ea-private/logs/graph-client.log    # the graph_actions runs (chat, mediator)
python3 preprocessor/retry_policy.py         # the breakers, open and all
cat ~/.ea/state/tick-backoff.json            # the jobs skipping ticks
```

Compare the minute of the first 429 with the crontab. Jobs that start in
the same minute (the `:20` closure scrubber run beside the 2-, 5- and
10-minute ticks) add up against Exchange's per-mailbox limits.

**Fix:** none is needed for a short throttle. The breaker and the skips
clear on their own. For a recurring throttle, move the heavy job off
the shared minute in the crontab master, or lower its read volume.

**Detection:** sentinel check `circuit_breakers` lists each open breaker
by key and says what it does. `graph` means the owner's own mail actions
still try once each. `graph-background` means background mail jobs are
failing fast.

## The pause cannot be read

**Symptom:** no scheduled run asks a model, chat answers nothing, and each run's
log has one `REFUSED: the pause cannot be read` line.

**Cause:** `~/.ea/config/ea-config.json` or `~/.ea-private/policy.json` is
there and cannot be used, so a pause in it could be missed.

**Fix:** `python3 scripts/ea-doctor.py`. Its `chat pause` rows (`pause` in a
mode with no chat) name the file, the reason and the repair.

**Detection:** the status light says the work is held, with or without the
sentinel; sentinel check `pause_readable`.

## The record of which mail and calendar to read cannot be read

**Symptom:** no new mail in the ledger, no briefing, no meeting times. Each
job's log ends in one line: "Tacitus cannot read the file that says which mail
and calendar are yours, so it reads neither." The job exits with code 75.

**Cause:** `~/.ea-private/accounts.json` (without it, the `backend` block of
`native-accounts.json`) is there and is damaged or fails the owner checks. No
job takes the default then, since the default may be another account.

**Fix:** `python3 scripts/ea-doctor.py`. Its `backend choice` row names the file
and the reason. Run setup again, or `python3 preprocessor/accounts.py set
--mail <graph|gmail|macos> [--mail-account <address>] --calendar <graph|google|macos>`.

**Detection:** the status light, with or without the sentinel; Home says it
where today's calendar is.

## Incident-note template (`docs/_local/incidents/YYYY-MM-DD-slug.md`)

```markdown
# <date>: <one-line title>
**Symptom:** what was observed, by whom, when.
**Root cause:** the actual mechanism, not the proximate error.
**Fix:** commands run / commits landed (hashes).
**Detection:** which sentinel check (or new check added) catches a recurrence.
**Prevention:** architecture change that removes the failure class, if any.
```
