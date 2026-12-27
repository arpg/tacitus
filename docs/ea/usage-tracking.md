## Usage tracking

The bot appends the plan usage (session % and weekly %) of the provider
that ran the turn to every response footer: Claude's below, Codex's under
"Codex and the local model". The user can also type "usage" or "quota" in chat for
a detailed report, answered by the bot without a model turn.

The numbers come from the Claude runs the EA starts. Each
`claude -p --output-format stream-json` run prints a `rate_limit_event`
with the plan's windows. The owner processes that read the run (the bot
for the chat lanes, `log_claude_cost.py` for the cron and plugin pipes)
save the latest one to `claude-rate-limits.json` in the owner-private
dir (`preprocessor/rate_limits.py`). These runs all use the resident's
Claude login (ea-bot), the account whose quota the EA spends. The owner's
own Claude login is a different account with its own quota.

- The footer reads the saved reading and makes no API call. A reading
  older than 10 minutes shows its age ("checked 2h ago").
- The `usage` command reads the saved reading when it is under 30
  minutes old. Otherwise it starts a one-word Claude run on the cheapest
  model (at most once every 5 minutes), whose stream saves a new reading.
  This run spends a little quota, so a footer never starts one. When the
  run gives no reading, the report shows the older one with its age.
- With no reading at all, the footer shows the time alone, and the
  report says that there is no usage to show yet.
- The numbers do not depend on how the resident signed in to Claude: a
  browser login and a long-lived token give the same report.

### Codex and the local model

A reply's footer shows the plan of the provider that ran its turn
(`preprocessor/turn_usage.py`), never another's.

- A Codex turn shows Codex's windows: the 5-hour window as "session" and
  the weekly window as "weekly", with their reset times. They come from
  the reading `codex_harness.limits` saves in the owner-private dir, read
  with no call. A reading older than 10 minutes, or none, starts one
  `codex app-server` read in the background (at most once every 10
  minutes), so a later reply has it; the reply never waits for it. The
  age note follows the same rule as Claude's.
- A turn on the local model shows its time alone: it has no plan.
- With no reading, or a failed one, the footer shows the time alone.
- The `usage` command adds Codex's windows under Claude's report where
  some task runs on Codex.
