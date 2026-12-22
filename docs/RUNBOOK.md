# EA System Runbook

Operational procedures for known failure modes. One section per incident
class: symptom → diagnosis → fix → how the system now detects it.
Per-occurrence notes go in `docs/_local/incidents/<date>-<slug>.md`
(gitignored); this file holds the durable playbooks.

The sentinel (`preprocessor/sentinel.py`, cron every 10 min) is the
primary detector for all of these. `python3 preprocessor/sentinel.py
status` prints all checks on demand.

---

## 1. Bot dead after reboot (2026-06-09)

**Symptom:** No responses in #ai-assistant; no bot process running.
Briefings may still post (cron is independent of the bot).

**Diagnosis:**
```bash
systemctl status ea-chat-bot          # system unit — the live one
pgrep -af ea-chat-bot.py              # expect exactly ONE process
```

**Fix:**
```bash
sudo systemctl start ea-chat-bot
systemctl is-enabled ea-chat-bot      # must be 'enabled' to survive reboot
sudo systemctl enable ea-chat-bot     # if not
```

**Detection:** sentinel checks `service_active` AND `service_enabled`
(the enabled check catches the time bomb *before* the next reboot).

**Root cause history:** the service was found dead AND disabled after a
reboot; nothing was watching. The internal watchdog only protects a
running process — it cannot start a stopped unit.

---

## 2. Duplicate bot / stale-code orphan (the double-reply class)

**Symptom:** Inconsistent replies; some messages handled with OLD
behavior; double-processing; or messages silently swallowed. Slack
Socket Mode round-robins events across all connected consumers, so a
second bot process steals a share of the traffic.

**Diagnosis:**
```bash
pgrep -af ea-chat-bot.py              # more than one => duplicate
systemctl --user is-active ea-chat-bot  # must NOT be active
systemctl show -p MainPID --value ea-chat-bot  # the legitimate PID
```

**Fix:** kill every ea-chat-bot.py PID that is not the system unit's
MainPID. If a user-level unit file reappears at
`~/.config/systemd/user/ea-chat-bot.service`, delete it and
`systemctl --user daemon-reload` — the ONLY unit is the system one.

**Detection:** sentinel check `no_duplicate_bot`; the deploy hook's
orphan reaper (post-commit) kills non-MainPID bot processes after each
deploy.

**Root cause history:** the deploy hook used to restart the *user*
unit: it started a duplicate consumer AND the reaper then killed the
system unit's process (it keyed MainPID off the wrong unit). Fixed
2026-06-09 (commit 731fe60): hook targets the system unit via a narrow
sudoers grant (`/etc/sudoers.d/ea-chat-bot`, restart-only).

**Unit name:** the bot is `ea-chat-bot.service` (it was `ea-slack-bot`
when Slack was the only chat front end). On a host whose unit still
carries the old name, `sudo bash deploy/rename-chat-bot.sh` moves the
unit, its drop-in and the sudoers grant over in one restart; until then
the deploy hook and the sentinel fall back to the old unit. The tree no longer carries an `ea-slack-bot.py` shim: a
unit whose ExecStart still names it needs the rename first.

---

## 3. Zombie websocket (bot alive, hears nothing)

**Symptom:** Bot process running, service active, but no reactions to
Slack messages. Logs show no RAW message events while messages are
being sent.

**Diagnosis:**
```bash
tail -50 ~/.ea-private/logs/chat-bot.log      # (slack-bot.log on an older install) look for reconnect loops / silence
journalctl -u ea-chat-bot --since "1 hour ago" | tail -30
```

**Fix:** `sudo systemctl restart ea-chat-bot` (the only sudoers-granted
verb). The watchdog should have done this automatically — if it didn't,
capture the log tail into an incident note before restarting.

**Detection:** in-bot watchdog thread runs `auth_test` every 5 min with
a HARD 30 s timeout (enforced since 2026-06-09 — before that a hung
socket hung the watchdog itself) and exits the process on failure;
systemd `Restart=always` revives it.

---

## 4. Briefing ran but never reached the chat

**Symptom:** No morning briefing in the channel; agent log says the run
completed.

**Diagnosis:**
> **Where logs live.** Logs written only by owner processes (the bot's
> crons, agents, plugins, sentinel, the mediator) are in
> `~/.ea-private/logs` (owner-private, ea-bot cannot reach). Logs an
> ea-bot process writes stay in `~/.ea/logs` (`fetch-url.log`,
> `missed-closures.log`). See docs/security-model.md, "Owner services off the
> ea-bot tree"; docs/SETUP.md, "Logs", has each log's bound.

```bash
cat ~/.ea/state/agent-post-success.json   # marker written only on real post
cat ~/.ea/state/agent-last-run.json       # 4AM-local gate record (= ran)
ls -t ~/.ea-private/logs/morning-briefing-*.log | head -1 | xargs tail -30
cat ~/.ea/state/deferred-posts.json       # quiet-hours queue stuck?
```
`last-run` has today but `post-success` doesn't → the Slack post failed
(webhook outage, validation failure). Neither has today → cron or the
4AM-local gate never fired.

**Fix:** re-run by hand: `/home/<you>/ea-system/run-agent.sh
morning-briefing`. If the deferred queue is stuck, flush:
`python3 preprocessor/quiet_hours.py flush --force`.

**Detection:** sentinel checks `briefing_posted` / `afternoon_posted` /
`weekly_audit` (post markers, with ran-vs-posted disambiguation),
`deferred_queue`, and `recent_failures`.

---

## 5. Cron silently dead / crontab drift

**Symptom:** Everything stops at once (briefings, ledger sync, sentinel
itself if cron is fully dead).

**Diagnosis:**
```bash
ls -l ~/.ea-private/logs/ledger-sync.log   # mtime is the 15-min heartbeat
diff <(crontab -l) $HOME/crontab.master
systemctl status cron
```

**Fix:** `crontab $HOME/crontab.master` reinstalls the master. Edit
the MASTER, never `crontab -e`: the sentinel flags drift in either
direction.

**Detection:** sentinel checks `cron_heartbeat` (ledger-sync mtime) and
`crontab_drift`. Note: if cron itself is dead the sentinel doesn't run
either — that case surfaces as total silence; the daily rhythm of
briefings is the human-level backstop.

---

## 6. Calendar source silently empty

**Symptom:** Scheduling proposals conflict with real meetings; a Google
account's events are missing from availability.

**Diagnosis:** check `calendar_fetch_errors` in
`~/.ea/state/briefing-latest.json`; re-run
`python3 preprocessor/google_calendar_client.py get-events --email
<acct> --start <iso> --end <iso>` and look for auth errors.

**Fix:** refresh the account token (see docs/AUTHENTICATION.md).

**Detection:** `calendar_fetch_errors` is populated by
google_calendar_client/preprocess and the briefing skills MUST lead
with a `:warning:` when it is non-empty (since 2026-06-09 — before
that, a dead account read as "completely free").

---

## 7. Resident pane stalled or down (2026-06-10)

**Symptom:** Slack messages answered slowly or with ":hourglass: still
working / needs attention"; or replies come from the per-thread
fallback lane (footer lacks `_EA resident:`).

**Diagnosis:**
```bash
bash scripts/ea-resident-pane.sh status   # healthy / down
~/attach-ea.sh                            # look at the live session
python3 preprocessor/resident_bridge.py status
```
Things you may find in the pane:
- *Bypass Permissions acceptance dialog* (fresh ea-bot config): select
  "Yes, I accept" — `ensure` pre-seeds this but version changes can
  re-prompt.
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
while the pane is down — messages are never lost, but they lose the
shared-conversation context until the pane returns.

**Detection:** sentinel check `resident_pane`; bot logs
"Resident bridge unavailable — falling back".

**Root cause history:** 2026-06-10 — a tool permission prompt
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

The reconciler never touches events lacking `[auto]` in the title. Its
Slack summary posts to the personal channel and respects quiet hours, so
an overnight change surfaces with the morning digest.

---

## 9. Chat frontend switch and rollback

The chat platform is `chat.frontend` in the chat block, which the bot
reads from the owner-private `~/.ea-private/chat.json`: `"web"` (the web
chat, self-hosted and recommended) or `"slack"`. An install with no
`chat` block runs Slack. Any other value stops the bot at start
(`unknown chat frontend ...; expected one of slack, memory, web`), and
the doctor's `chat: frontend` row fails until the block names `web` or
`slack`.

**Switch to the web chat:** `"frontend": "web"` and the `web` block of
SETUP.md "Web chat" (step 1) in `~/.ea-private/chat.json`; the
`tailscale serve` line of step 2; `sudo systemctl restart ea-chat-bot`
(the unit name stays). The log shows `web chat serving on
127.0.0.1:8470/chat/`. To try it beside Slack first, keep
`"frontend": "slack"` and add `"shadow": "web"` (SETUP.md "Beside Slack
(shadow mode)").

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
5 minutes and exits on failure; systemd restarts it. `ea-doctor.py`
checks the secrets for the configured frontend (the two Slack tokens)
and the web chat's settings, sign-in, store and backup (its `web chat:`
rows).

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

The lane comes from the caller: `graph_get(..., lane=)`, else
`EA_GRAPH_LANE` (a cron script sets `background`, the CLIs a chat turn
runs default to `interactive`), else background. A mediated request
carries the caller's `EA_GRAPH_LANE` in its `lane` field; the mediator
runs the child in `background` only when the request asks for it. A
background failure never opens the interactive breaker, so the person's
own requests keep working while the ticks are throttled.

An interactive call also stops retrying once its next wait would take it
past 45 s from its first attempt (the mediator ends its child at 120 s). A throttled `graph_actions` verb
exits 75 with one plain line on stderr, which the EA passes on. A
`scheduling_engine.py` verb exits 75 the same way when Graph stayed
throttled or down (HTTP 502, 503 or 504, a timeout, no connection)
through a call's retries: "Outlook did not answer (Microsoft returned
HTTP 504). Run the same command again in a minute." Microsoft's 504s
come in bursts of a few minutes; a run after the burst succeeds.

The mail tagger and `ledger_sync check` back off further: a tick that met
a 429 makes the job's next 3 ticks skip (`~/.ea/state/tick-backoff.json`)
and logs one line per skip.

### The ledger sync's reads

`ledger_sync check` reads the mailbox one of three ways, the owner's
setting `reads` in `~/.ea-private/ledger-sync.json`:

| `reads` | Requests a run | What decides |
|---|---|---|
| `per-row` | about 1.3 a candidate row (its message, and its thread when the id is gone) | each row's own read |
| `shadow` (default) | `per-row`'s, and 2 more | each row's own read; the listing's plan is compared with it |
| `listing` | 2 (the inbox's count and its one-page listing), and the rows an answer can change | the listing, with every row read once a day |

`python3 /opt/ea-system/preprocessor/ledger_sync.py reads` prints the
setting, the last seven days (runs, runs compared, the plan's listed,
skipped and read rows, disagreements, runs whose listing could not be
used, and each way's requests on the compared runs) and the last
disagreements by row id. Home's first visit of a week says how many there
were last week.

- A disagreement names a row whose listing answer differed from its own
  read: a listed row its read did not find in the inbox, or a skipped row
  its read found in the inbox or changed. One now and then is a move made
  between the run's reads and its listing. Several, or one a day on the
  same row, mean the listing misses something: keep `shadow` and look at
  that row's mail.
- A run whose listing cannot be used (its length is not the folder's
  count, an id is listed twice, the listing failed) reads every row, so
  it costs what `per-row` costs and decides as it does.
- After a few days with no disagreement:
  `python3 /opt/ea-system/preprocessor/ledger_sync.py reads --set listing`.
  `--set shadow` or `--set per-row` goes back at once; the next run reads
  the new setting.

The closure scrubber's hourly check bounds its own reads
(`closure_scrubber.read_graph`): Sent Items, the inbox and the archive for
14 days, and the calendar from the earliest open scheduling row (7 days
back at most) to 14 days ahead, each with only the fields its signals use
and a cap on pages. The run has a 240-second limit and one retry ladder:
after a call has retried, a later failure ends the reads, and the run logs
one `Graph reads ended early` line and scrubs with what it read.

**Diagnosis:** each call that meets a 429 logs one warning with Graph's
`Retry-After` and the first 200 characters of its answer, which names
the limit (`ApplicationThrottled`, `MailboxConcurrency`):

```bash
grep -h "WARNING: Graph HTTP 429" ~/.ea-private/logs/*.log | tail
tail ~/.ea-private/logs/graph-client.log    # the graph_actions runs (chat, mediator)
python3 preprocessor/retry_policy.py         # the breakers, open and all
cat ~/.ea/state/tick-backoff.json            # the jobs skipping ticks
```

Compare the minute of the first 429 with the crontab: jobs that start in
the same minute (the `:20` closure scrubber run beside the 2-, 5- and
10-minute ticks) add up against Exchange's per-mailbox limits.

**Fix:** none is needed for a short throttle; the breaker and the skips
clear on their own. For a recurring one, move the heavy job off the
shared minute in the crontab master, or lower its read volume.

**Detection:** sentinel check `circuit_breakers` lists each open breaker
by key and says what it does: `graph` (the owner's own mail actions still
try once each) or `graph-background` (background mail jobs are failing
fast).

## Incident-note template (`docs/_local/incidents/YYYY-MM-DD-slug.md`)

```markdown
# <date> — <one-line title>
**Symptom:** what was observed, by whom, when.
**Root cause:** the actual mechanism, not the proximate error.
**Fix:** commands run / commits landed (hashes).
**Detection:** which sentinel check (or new check added) catches a recurrence.
**Prevention:** architecture change that removes the failure class, if any.
```
