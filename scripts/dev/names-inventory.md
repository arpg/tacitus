# Slack and Codex names: the inventory

Every name in the tree that says Slack (or "ghost" for the Codex
harness), what it is, and what the renames in `scripts/dev/rename_names.py`
do with it. "About" says whether the thing is Slack's alone (keep), or
serves every chat front end (general). "Contract" marks a name that lives
outside the code: a file under `~/.ea` or `~/.ea-private`, a key in the
owner's config, a cron line, a log path, a key the prompts read, a unit
name, a setting a person types. A contract name is renamed only with a
compatibility read, so a running install needs no step from its owner.

Counts are `git grep` matches in the whole tree before the renames; the
script's `count` prints the current numbers.

## Renamed

| Name | Kind | About | Contract | Now | Family |
|---|---|---|---|---|---|
| `preprocessor/slack_sessions.py` (86) | module, CLI | general: the thread-to-session registry for every front end | imported by the owner's shell (`scripts/ea-bot-shell.sh`) and named in root `CLAUDE.md` | `session_registry.py`; the old path is a shim that imports and runs the new module | session_registry |
| `tests/test_slack_sessions*.py` | test files | general | no | `tests/test_session_registry*.py` | session_registry |
| `preprocessor/slack_outbox.py` (95) | module, resident CLI (`--read-as-resident`) | general: file delivery on every front end | the bot runs it as the resident by path (`sudo -u ea-bot python3 -I <path>`); the owner's sudo rule allows any command as ea-bot, and the path comes from `__file__` | `chat_outbox.py`; old path a shim that also runs under `-I` | chat_outbox |
| `preprocessor/slack_notifier.py` (113) | module | general: the zero-token alerts over `chat_notify` | imported by plugins outside the tree and by `run-plugin.sh` | `chat_alerts.py`; old path a shim | chat_alerts |
| `post_to_slack` (68) | function | general | called by plugins | `post_to_chat`; `post_to_slack` stays as an alias in `chat_alerts` | chat_alerts |
| `import slack_notifier as slack` (10) | import alias in launchers | general | no | `import chat_alerts as alerts` | chat_alerts |
| feature flag `"slack"` in `ea_config.PROFILE_FEATURES` | dict key, `features` JSON | general: has a chat front end | `ea_config.py feature slack` in scripts; no owner file stores it | `"chat"`; `feature slack` still answers | chat_feature |
| `HAS_SLACK` (17) | shell variable (`run-agent.sh`, `setup.sh`) | general | no (not exported) | `HAS_CHAT` | chat_feature |
| `NEEDS_SLACK` (17) | doctor global | general | no | `NEEDS_CHAT` | chat_feature |
| `SLACK_CHECK_ENTRIES`, `SLACK_MAINTENANCE_ENTRIES` | shell variables in `setup.sh` | general: the chat modes' cron lines | no (the cron lines they hold keep their text) | `CHAT_*_ENTRIES` | chat_feature |
| `recent_slack_messages` (35) | briefing JSON key | general: the EA channel's last 24 hours | yes: root `CLAUDE.md` rule 2, two skills, `docs/ea/briefing-data.md`, `run-agent.sh` prompt lines, the eval fixtures | `recent_chat_messages`. A cron lane's briefing is written by the same run that reads it; a chat turn on a briefing from before the deploy reads one stale key for at most one run | briefing_keys |
| `mentioned_in_slack` (8) | briefing item key | general | read from a stored briefing by the remote planner | `mentioned_in_chat`; the planner also reads the old key | briefing_keys |
| `in_slack` (remote planner candidate) | key in the remote briefing prompt | general | the planner prompt (pack snapshot `remote_briefing`) | `in_chat`, prompt and code together | briefing_keys |
| `annotate_slack_mentions`, `slack_summary`, `slack_messages`, `slack_48h` | function and locals in `preprocess.py` | general | no | `annotate_chat_mentions`, `chat_*` | briefing_keys |
| `OWNER_SLACK_USER_ID` (61) | bot module constant | general: `FRONTEND.owner_id` on every front end | no (tests patch it) | `OWNER_USER_ID` | owner_user_id |
| `preprocessor/codex_ghost.py` (141) | module, CLI | the production Codex harness plus the ghost arm | run by path from `run-agent.sh`, imported by the mail mediator (an owner service that may run an older copy until it restarts), named in docs | `codex_harness.py`; old path a shim that imports and runs it | codex_harness |
| `tests/test_codex_ghost.py` | test file | | no | `tests/test_codex_harness.py` | codex_harness |
| `deploy/enable-codex-ghost.sh` (12) | owner install step | the Codex setup for the harness | yes: docs, the setup skill and an owner's notes name it | `deploy/enable-codex.sh`; the old path runs it with the same arguments | codex_harness |
| "the Slack bot" (29) | prose in comments, docs, two printed lines | general: the chat bot | no (`deploy/rename-chat-bot.sh` keeps the old unit description it matches) | "the chat bot" | prose |
| `## 3. Slack Bot Message Flow`, `### 4a. Slack Bot Prompt` | `docs/ARCHITECTURE.md` headings | general | no anchor links to them | "Chat Bot" | prose |
| `## 4. Briefing ran but never reached Slack` (RUNBOOK), `## Scheduler trace (the Slack guidepost)` (SCHEDULING) | doc headings | general | no | "the chat" | prose |
| Docstrings: "Per-Slack-thread Claude session registry", "Prompt routing logic for the EA Slack bot", "Slack notifier for EA preprocessor", "The Codex ghost arm" | module docstrings | general | no | say what the module is | per family |
| `where` lines of the conversation index: "Slack thread 'x'", "(Slack, main channel)", "(a Slack turn ...)" | model input in every chat turn | general | read by the model only | "chat thread", "(main channel)", "(a chat turn ...)" | prose |
| Tool answers in `graph_actions.py`/`graph_client.py`/`scheduled_sends.py`/`mail_mediation.py`: "Post ... to Slack and wait", "requires Slack approval", "after a Slack button" | model input when a gated verb lacks its token | general | no parser | "the chat" | prose |
| Run-log lines: "Posted to Slack.", "Slack post FAILED", "Posting to Slack channel", "Skipping ... Slack post", "Slack reader/reconciliation" | `run-agent.sh`, `run-plugin.sh`, `preprocess.py` | general | no parser reads them (checked: sentinel, reports, `docs/_local`) | "the chat" | prose |
| `ea-bot-shell.sh` lines: "Slack thread_ts", "in Slack, in any thread", "as its own Slack room" | printed to the owner | general | no | "the chat", "thread key" | prose |
| "already discussed in Slack" | a `today_top` reason in the briefing JSON | general | read by the model only | "already discussed in the EA channel" | briefing_keys |

## Kept

| Name | Kind | About | Contract | Why it stays |
|---|---|---|---|---|
| `~/.ea/state/slack-sessions.json` | state file | general | yes | Written by the bot (an owner process, through the resident), the ea-bot shell's `adopt` and the room tools. The bot is long-lived: a new file name would split the registry between the running bot and every process started after the deploy until the bot restarts, and rows written in that window would be lost. The module reads and writes it under a neutral constant (`REGISTRY`). |
| `~/.ea-private/logs/slack-bot.log`, `chat-bot.log` | bot log | general | yes | In the owner-private directory, which no step here may touch. A new web-chat install writes `chat-bot.log`; an install that has `slack-bot.log` keeps appending to it, so no file moves. One helper (`log_paths.bot_log_path`) names the file in use for the bot, the sentinel, the doctor, `update.py`, `repair_room_links.py` and the reply-check report. |
| `slack_webhooks.json` (`~/.ea-private`, `~/.ea/config`, `config/`) | config file | Slack: incoming-webhook URLs | yes | Holds Slack webhooks; the web chat never reads it. |
| `ea-slack-bot.service` fallbacks (`post-commit`, `sentinel.py`, `update.py`, `deploy/rename-chat-bot.sh`) | unit name | general | yes | The old unit on a host where the root step has not run; the fallback is the compatibility read. |
| `[slack-dispatch thread=... id=...]`, `DISPATCH_LEAD` "Slack dispatch from the user" | resident wire marker | general | yes | Typed into the live resident pane and parsed back out of its transcript (`resident_bridge`, `session_index`); the resident's primer, sent once at its start, names it. A new marker would not match a pane started before the deploy. |
| `thread_ts` (886 lines) | the thread key everywhere | general | yes | In the registry rows, staged files the model writes (`pending-channel.json`), the web app's protocol and the cards. A rename touches every layer at once for no change in behavior. |
| `EA_SLACK_CHANNEL_ID`, `EA_SLACK_CHANNEL_NAME`, `EA_SLACK_OWNER_ID`, `EA_SLACK_*` | settings in `~/.ea/.env` | Slack: Slack channel and member ids | yes | Read by the Slack adapter; the web chat has its own settings. |
| `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `slack-bot-token`, `slack-app-token`, `slack-channel-id`, `slack-channel-name-env`, `slack-owner-id` | secrets, setup answers | Slack | yes | The Slack app's credentials and ids. |
| `slack_channel_name` (user-profile.json), setup answer `slack-channel-name` | profile key | Slack: the overlay names it only on a Slack install | yes | Slack's channel name. |
| `post_slack_summary`, `tier-post-slack-summary` | autonomy task key | general | yes: a key in the owner's `autonomy-tiers.json` that the model reads | No code reads it; renaming would leave two names for one task across installs, and the model reads whichever the owner's file holds. Listed for a later pass with a tier-name alias in `autonomy_tiers.py`. |
| `"frontend": "slack"`, the `slack` block of `chat.json`, `FRONTENDS`, `SlackFrontend`, `slack_frontend.py`, `slack_bolt`, `slack_sdk`, `SlackError`, `check_slack`, `REQUIRED_SLACK_SCOPES`, `SLACK_LLM_GRANTS`, `SLACK_POST_URL`, `_send_slack`, `slack_escape`, `slack_defang`, `slack_spans`, `slack_inert`, `_SLACK_*_RE`, `_SLACK_PS`, `SLACK_LIKE_PROMPT_STRINGS`, `_trusted_slack_owner`, `slack_owner`, `mcp__claude_ai_Slack__*` | the Slack adapter and its settings | Slack | some | Slack's own code and the Slack MCP tool names. |
| `slack_reader.py`, `slack_upload.py` | shims | general | yes | Already shims over `chat_read` and `chat_upload`; the model's tool grant and a plugin skill name `slack_upload.py`. |
| `_strip_slack_markup`, `_SLACK_BUTTON_VALUE_MAX` (bot) | functions, constants | Slack: the mrkdwn markup and Slack's button limit | no | Name the format and the limit they handle. |
| `slack_name`, `slack_archived`, `in_slack` (bot locals), `scheduler_trace_posted_to_slack` (bot) | locals and a trace field in `ea-chat-bot.py` | general | the trace field is in stored traces | Local to the bot file, which other pull requests are editing; they move with the split of `ea-chat-bot.py`. |
| `_post_slack` (`scheduled_sends.py`) | module-private function | general | no | `tests/test_chat_notify.py` compares it by name with its pre-migration source from git. |
| `trace_slack`, Opik project `ea-slack` | trace function and project | general | yes: the project name on the trace server | The traces of a renamed project start over. |
| `PORTED_MARK` "from Slack" | marker on threads ported from Slack | Slack | yes: in stored threads | Matches messages already in the store. |
| "Posted chunk N/M to Slack thread" | bot log line | general | yes | Parsed by `repair_room_links.py` and `reply_check_report.py`; it is in `ea-chat-bot.py`. |
| `source: "slack"` (`config/preferences.json`), notes in config templates | data values, template prose | | the owner's copies | Values in records and seed text; the owner's files are his. |
| `CONTACT_SLACK`, `OPEN_SLACK_S`, `COMMIT_SLACK_S` | constants | not the product: "slack" as a time margin | no | Not about Slack. |
| `tests/test_slack_frontend.py`, `test_slack_card_*.py`, `tests/fixtures/slack_cards/`, `slack-format-valid.json` | tests and fixtures | Slack | no | Test the Slack adapter and Slack's format. |
| `CHANGELOG.md`, `changelog.d/`, `docs/AUDIT-2026-09-06.md` | history | | | Records of what was true when written. |

## Codex "ghost" names

| Name | Contract | Decision |
|---|---|---|
| `preprocessor/codex_ghost.py` | run by path, imported by the mediator | renamed `codex_harness.py`, shim at the old path |
| `ghost.codex` (owner-private config key) | yes, `~/.ea-private` | kept: the key that opens a ghost window, still a ghost |
| `codex-ghost/` store (owner-private) and `~/.ea/state/codex-ghost/` scratch | yes, on disk | kept: `~/.ea-private` is not touched; the scratch root is made by the enable step |
| `ghost_answer`, `is_ghost_read`, `RUN_PREFIX`, `_codex_ghost_turn` (bot) | no | kept: they are the ghost arm, which still exists inside the harness |
| `deploy/enable-codex-ghost.sh` | named in docs | renamed `deploy/enable-codex.sh`, wrapper at the old path |

## Outside the tree (checked read-only)

- Cron: the owner's crontab and `crontab.master` name none of the renamed
  modules or scripts (only comments say Slack).
- Plugins under `~/.ea/plugins`: no plugin imports a renamed module;
  their posts go through `run-plugin.sh`. The deck plugin's skill names
  `slack_upload.py`, which stays. A plugin skill names "the
  slack_notifier" in prose; the shim keeps that module.
- `docs/_local` owner scripts: none names a renamed module or script.
- The mail mediator runs from a root-owned copy and imports the Codex
  module by name on first use; the shim answers until it restarts, and
  the deploy hook restarts it when `codex_harness.py` changes.
