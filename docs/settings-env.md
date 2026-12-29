# Environment settings

Every `EA_*` name the code reads, made by `scripts/env_table.py` from the
source: the files that mention it and its default where one call shows it.
A name with no default has none in the code, or sets it in more than one
form. `tests/test_env_table.py` fails when a name is in the code and not
here. Run `python3 scripts/env_table.py --write` to remake this file.

| Name | Read in | Default |
|---|---|---|
| `EA_APPLY_HOST` | `deploy/apply-host-macos.sh`, `deploy/apply-host.sh`, `scripts/install/setup-ea-user-macos.sh`, `scripts/install/setup-ea-user.sh` |  |
| `EA_AUDIT_NO_FETCH` | `preprocessor/open_claims_audit.py` |  |
| `EA_AUDIT_REFRESH` | `deploy/apply-host.sh`, `deploy/audit-refresh.sh` |  |
| `EA_BOT_CLAUDE` | `scripts/ea-bot-shell.sh`, `scripts/install/setup-ea-user-macos.sh`, `scripts/install/setup-ea-user.sh` |  |
| `EA_BOT_COLLECT_OUT` | `run-plugin.sh` |  |
| `EA_BOT_EA_DIR` | `scripts/install/setup-ea-user-macos.sh`, `scripts/install/setup-ea-user.sh` |  |
| `EA_BOT_HOME` | `deploy/apply-host-macos.sh`, `deploy/apply-host.sh`, `deploy/docker/entrypoint.sh`, `deploy/enable-codex.sh`, `deploy/enable-dashboard.sh`, `deploy/enable-deck-builder.sh`, and 32 more | `/home/ea-bot` |
| `EA_BOT_PLUGIN_DIR` | `run-plugin.sh` |  |
| `EA_BOT_PLUGIN_STATE` | `run-plugin.sh` |  |
| `EA_BOT_PYTHON3` | `run-plugin.sh` |  |
| `EA_BOT_REAL` | `scripts/ea-bot-shell.sh` |  |
| `EA_BOT_SCRIPT_DIR` | `ea-chat-bot.py`, `preprocessor/chatbot/claude_run.py`, `preprocessor/chatbot/doc_review_watch.py`, `preprocessor/chatbot/file_drop.py`, `preprocessor/chatbot/room_sessions.py`, `preprocessor/chatbot/turn_after.py`, and 10 more | `str(BOT_HOME / 'ea-system')` |
| `EA_BOT_TREE` | `preprocessor/arm_backtest.py` |  |
| `EA_BOT_UID` | `scripts/install/setup-ea-user-macos.sh`, `scripts/install/setup-ea-user.sh` |  |
| `EA_BOT_USER` | `deploy/enable-deck-builder.sh`, `deploy/models.sh`, `deploy/pin-auth-dir.sh`, `ea-chat-bot.py`, `preprocessor/chatbot/claude_run.py`, `preprocessor/chatbot/file_drop.py`, and 6 more | `ea-bot` |
| `EA_BRAND_FILE` | `install.sh`, `preprocessor/brand.py`, `scripts/install/product_name.py`, `scripts/install/setup_questions.py` |  |
| `EA_BREW_PREFIXES` | `deploy/apply-host-macos.sh` | `/opt/homebrew /usr/local` |
| `EA_BRIEFING_MODEL` | `run-agent.sh`, `scripts/ea-doctor.py`, `scripts/owner-io.sh` | `${EA_MODEL:-claude-opus-5-5}` |
| `EA_BROWSER_APPROVAL` | `preprocessor/browser_gate.py` |  |
| `EA_BROWSER_DIRECT` | `preprocessor/browser_gate.py`, `preprocessor/mail_mediator.py`, `preprocessor/web_browser.py` |  |
| `EA_CALENDAR_OWNER_SIDE` | `preprocessor/mail_mediation.py` |  |
| `EA_CANNED_CALENDAR` | `preprocessor/sched_agent.py`, `preprocessor/scheduling_engine.py` | `''` |
| `EA_CARD_ACTION` | `preprocessor/plugin_cards.py` |  |
| `EA_CARD_ID` | `preprocessor/plugin_cards.py` |  |
| `EA_CARD_ITEM` | `preprocessor/plugin_cards.py` |  |
| `EA_CARD_TOKEN` | `preprocessor/overleaf_tools.py`, `preprocessor/plugin_cards.py`, `preprocessor/publish_gate.py`, `preprocessor/site_tools.py` |  |
| `EA_CHANNEL_LABEL` | `ea-chat-bot.py`, `preprocessor/chatbot/turn_session.py` |  |
| `EA_CLAUDE_BIN` | `preprocessor/claude_cli.py`, `preprocessor/claude_login.py`, `preprocessor/mail_tagger.py` |  |
| `EA_CLAUDE_HOME` | `preprocessor/session_index.py` | `str(Path.home() / '.claude')` |
| `EA_CLAUDE_PROBE` | `preprocessor/claude_cli.py` | `''` |
| `EA_CLAUDE_PROJECT_DIR` | `preprocessor/session_index.py` |  |
| `EA_CLAUDE_SESSIONS_DIR` | `preprocessor/session_registry.py` |  |
| `EA_CLOSURE_CORPUS_REAL` | `preprocessor/closure_harness.py` |  |
| `EA_CODEX_APPARMOR` | `preprocessor/codex_confined.py` |  |
| `EA_CODEX_BIN` | `deploy/enable-codex.sh`, `preprocessor/codex_cli.py`, `preprocessor/hosted_text.py`, `scripts/ea-doctor.py`, `scripts/update.py` | `codex` |
| `EA_CODEX_CLI` | `scripts/ea-doctor.py` |  |
| `EA_CODEX_MODEL` | `deploy/enable-codex.sh` |  |
| `EA_CODEX_SRC` | `deploy/enable-codex.sh` |  |
| `EA_CONTAINER` | `preprocessor/codex_login.py`, `preprocessor/log_paths.py`, `preprocessor/mail_mediation.py`, `preprocessor/sentinel_host.py`, `scripts/ea-doctor.py` |  |
| `EA_CORE_DIR` | `preprocessor/plugin_install.py`, `preprocessor/plugin_registry.py` |  |
| `EA_CRONTAB_MASTER` | `preprocessor/sentinel.py` |  |
| `EA_CRON_DIR` | `deploy/deny-resident-cron.sh` | `/usr/lib/cron` |
| `EA_DASH_BIND` | `deploy/enable-dashboard.sh`, `preprocessor/project_dashboard.py`, `scripts/ea-doctor.py` | `''` |
| `EA_DASH_PORT` | `deploy/enable-dashboard.sh`, `preprocessor/project_dashboard.py`, `scripts/ea-doctor.py` | `8377` |
| `EA_DASH_TOKEN` | `deploy/enable-dashboard.sh`, `deploy/macos/ea-service-run.sh`, `preprocessor/owner_trust.py`, `preprocessor/project_dashboard.py`, `scripts/ea-doctor.py` | `''` |
| `EA_DEBUG` | `ea-chat-bot.py`, `preprocessor/graph_client.py`, `scripts/owner-io.sh` |  |
| `EA_DECKS_ROOT` | `preprocessor/fetch_url.py`, `preprocessor/mail_mediation.py` | `str(Path.home() / 'presentations')` |
| `EA_DIR` | `deploy/apply-host-macos.sh`, `deploy/apply-host.sh`, `deploy/docker/crontab.py`, `deploy/docker/entrypoint.sh`, `deploy/enable-dashboard.sh`, `deploy/enable-deck-builder.sh`, and 143 more | `str(Path.home() / '.ea')` |
| `EA_DIR_PHYS` | `scripts/install/setup-ea-user-macos.sh`, `scripts/install/setup-ea-user.sh` |  |
| `EA_DRAFT_BOT_REWRITE` | `preprocessor/draft_capture.py`, `preprocessor/draft_owner.py`, `preprocessor/email_writer.py` |  |
| `EA_DRAFT_OWNER_EDIT` | `preprocessor/draft_capture.py`, `preprocessor/draft_owner.py`, `preprocessor/email_writer.py` |  |
| `EA_DRAFT_WRITER` | `preprocessor/draft_capture.py`, `preprocessor/email_writer.py`, `preprocessor/graph_actions.py`, `preprocessor/keep_gate.py`, `preprocessor/mail_actions.py` |  |
| `EA_FORCE_MEDIATE` | `preprocessor/email_writer.py`, `preprocessor/mail_mediation.py`, `preprocessor/mail_mediator.py`, `preprocessor/mail_privacy.py` |  |
| `EA_GATEWAY_KEY_FILE` | `preprocessor/claude_cli.py` |  |
| `EA_GATE_ALLOW_UIDS` | `deploy/enable-graph-gate.sh`, `preprocessor/graph_gate.py` | `''` |
| `EA_GATE_CHAT_SIGNIN` | `deploy/enable-graph-gate.sh`, `preprocessor/graph_gate.py` |  |
| `EA_GATE_LOG` | `preprocessor/graph_gate.py` | `LOG_PATH` |
| `EA_GATE_MODE` | `deploy/enable-graph-gate.sh`, `preprocessor/graph_gate.py`, `scripts/boundary-audit.py` | `ENFORCE` |
| `EA_GATE_PASSKEYS` | `preprocessor/graph_gate.py` | `PASSKEYS_PATH` |
| `EA_GATE_PASS_HOURS` | `deploy/enable-graph-gate.sh`, `preprocessor/graph_gate.py` | `PASS_HOURS` |
| `EA_GATE_SEND_PER_DAY` | `deploy/enable-graph-gate.sh`, `preprocessor/graph_gate.py` | `SEND_PER_DAY` |
| `EA_GATE_SEND_PER_HOUR` | `deploy/enable-graph-gate.sh`, `preprocessor/graph_gate.py` | `SEND_PER_HOUR` |
| `EA_GATE_SOCKET` | `preprocessor/graph_gate.py` | `SOCKET_PATH` |
| `EA_GATE_TICKETS` | `preprocessor/graph_gate.py` | `TICKETS_PATH` |
| `EA_GID` | `scripts/install/setup-ea-user-macos.sh`, `scripts/install/setup-ea-user.sh` |  |
| `EA_GRAPH_GATE` | `deploy/enable-graph-gate.sh`, `deploy/macos/graph-gate.sh`, `preprocessor/graph_gate.py`, `preprocessor/graph_gate_client.py` |  |
| `EA_GRAPH_GATE_MARKER` | `preprocessor/graph_gate_client.py`, `preprocessor/outlook_signin.py` |  |
| `EA_GRAPH_GATE_SOCKET` | `preprocessor/graph_gate_client.py` |  |
| `EA_GRAPH_LANE` | `ea-chat-bot.py`, `preprocessor/codex_harness.py`, `preprocessor/mail_mediation.py`, `preprocessor/plugin_env.py`, `preprocessor/retry_policy.py`, `preprocessor/sched_agent.py`, and 2 more |  |
| `EA_HARNESS` | `install.sh`, `run-agent.sh`, `scripts/dev/rename_names.py` |  |
| `EA_HARNESS_FILE` | `deploy/docker/entrypoint.sh`, `deploy/models.sh`, `install.sh`, `scripts/install/owner_steps.py` |  |
| `EA_HOLD_CATEGORY` | `preprocessor/calendar_people.py`, `preprocessor/graph_client.py`, `preprocessor/native_accounts.py` |  |
| `EA_HOME` | `deploy/install-overleaf-token.sh` |  |
| `EA_ISOLATION_MODE` | `ea-chat-bot.py`, `run-agent.sh`, `scripts/install/setup-ea-user-macos.sh` |  |
| `EA_LANE_ROOT` | `preprocessor/session_registry.py` |  |
| `EA_LAUNCHD_DIR` | `deploy/apply-host-macos.sh`, `deploy/macos/resident-netpolicy.sh` | `/Library/LaunchDaemons` |
| `EA_LIBEXEC_DIR` | `deploy/macos/resident-netpolicy.sh` | `/usr/local/libexec` |
| `EA_LITERAL_COMMANDS` | `run-agent.sh`, `run-plugin.sh`, `scripts/ea-doctor.py`, `scripts/owner-io.sh` | `1` |
| `EA_LIVE_DIR` | `deploy/apply-host-macos.sh`, `deploy/apply-host.sh`, `preprocessor/release_packages.py`, `preprocessor/sentinel.py`, `preprocessor/status_light.py`, `preprocessor/update_status.py`, and 1 more | `/opt/ea-system` |
| `EA_MAIL_MEDIATION` | `deploy/docker/entrypoint.sh`, `preprocessor/mail_mediation.py` | `1` |
| `EA_MANAGED_CALENDAR_ID` | `preprocessor/google_calendar_client.py`, `preprocessor/mail_mediation.py` | `''` |
| `EA_MEDIATED_VERB` | `preprocessor/email_writer.py`, `preprocessor/graph_actions.py`, `preprocessor/id_handles.py`, `preprocessor/mail_mediation.py`, `preprocessor/mail_privacy.py` |  |
| `EA_MODEL` | `deploy/harden-permissions.sh`, `deploy/macos/ea-service-run.sh`, `deploy/macos/install-services.sh`, `ea-chat-bot.py`, `preprocessor/ea_config.py`, `preprocessor/model_tiers.py`, and 5 more | `'claude-opus-5-5[1m]'` |
| `EA_MODELS_FILE` | `deploy/docker/entrypoint.sh`, `deploy/models.sh`, `install.sh`, `preprocessor/codex_confined.py`, `scripts/ea-doctor.py`, `scripts/install/owner_steps.py`, and 1 more |  |
| `EA_NETPOLICY_ETC` | `deploy/macos/resident-netpolicy.sh` | `/etc/ea` |
| `EA_NETPOLICY_PY` | `deploy/macos/resident-netpolicy.sh` | `/usr/bin/python3` |
| `EA_NETPOLICY_RUN` | `deploy/macos/resident-netpolicy.sh` | `/var/run` |
| `EA_NONINTERACTIVE` | `scripts/install/setup.sh` | `0` |
| `EA_OWNER_RUN` | `preprocessor/mail_mediation.py`, `preprocessor/mail_mediator.py`, `preprocessor/owner_runs.py`, `scripts/ea-bot-shell.sh`, `scripts/ea-resident-inner.sh` | `''` |
| `EA_OWNER_USER` | `deploy/docker/entrypoint.sh` |  |
| `EA_PIN_EA_DIR` | `deploy/pin-auth-dir.sh` |  |
| `EA_PIN_FSTAB` | `deploy/pin-auth-dir.sh` | `/etc/fstab` |
| `EA_PLUGIN_DIR` | `preprocessor/plugin_cards.py`, `preprocessor/plugin_registry.py`, `run-plugin.sh` |  |
| `EA_PLUGIN_LEDGER` | `ea_plugins/ledger.py`, `preprocessor/plugin_registry.py`, `run-plugin.sh` |  |
| `EA_PLUGIN_LOCAL_COPY` | `preprocessor/plugin_install.py` |  |
| `EA_PLUGIN_NAME` | `ea_plugins/ledger.py`, `ea_plugins/mail.py`, `preprocessor/ledger.py`, `preprocessor/owner_rules.py`, `preprocessor/plugin_cards.py`, `preprocessor/plugin_registry.py`, and 1 more | `''` |
| `EA_POLL_DIRECT` | `preprocessor/mail_mediator.py`, `preprocessor/poll_filler.py` |  |
| `EA_PRESENTATIONS_SRC` | `deploy/enable-deck-builder.sh` |  |
| `EA_PRIVATE_DIR` | `botcore/botcore/chat/cards.py`, `deploy/apply-host-macos.sh`, `deploy/apply-host.sh`, `deploy/docker/crontab.py`, `deploy/enable-codex.sh`, `deploy/enable-tool-gateway.sh`, and 28 more | `~/.ea-private` |
| `EA_PROFILE` | `deploy/docker/entrypoint.sh`, `deploy/docker/prepare_ea_dir.py` | `reviewer` |
| `EA_PYTHON` | `install.sh` |  |
| `EA_REPLY` | `preprocessor/chatbot/dash_rewrite.py`, `preprocessor/graph_client.py` |  |
| `EA_REPLY_END` | `preprocessor/chatbot/dash_rewrite.py`, `preprocessor/graph_actions.py`, `preprocessor/graph_client.py` |  |
| `EA_REPLY_START` | `preprocessor/chatbot/dash_rewrite.py`, `preprocessor/chatbot/draft_reads.py`, `preprocessor/graph_actions.py`, `preprocessor/graph_client.py` |  |
| `EA_REPO` | `install.sh` |  |
| `EA_REPO_DIR` | `preprocessor/sentinel.py` |  |
| `EA_RESIDENT_DIRECT` | `preprocessor/mail_mediation.py` |  |
| `EA_RESIDENT_MODEL` | `preprocessor/ea_config.py`, `scripts/ea-doctor.py`, `scripts/ea-resident-inner.sh` | `claude-opus-5-5[1m]` |
| `EA_RESIDENT_ROTATE_THRESHOLD` | `scripts/ea-resident-pane.sh` | `300000` |
| `EA_RESIDENT_USER` | `deploy/deny-resident-cron.sh`, `deploy/ssh-deny-resident.sh`, `preprocessor/model_routing.py`, `preprocessor/owner_trust.py` | `ea-bot` |
| `EA_ROOM_PROJECT` | `preprocessor/chatbot/turns.py`, `preprocessor/project_store.py` |  |
| `EA_RUN_ID` | `preprocessor/antigravity_turn.py`, `preprocessor/arm_backtest.py`, `preprocessor/calendar_people.py`, `preprocessor/chatbot/arms.py`, `preprocessor/chatbot/claude_run.py`, `preprocessor/chatbot/drafts.py`, and 29 more | `''` |
| `EA_SCHEDULED_RUN_START` | `preprocessor/chat_notify.py`, `run-agent.sh` |  |
| `EA_SCHED_CHANNEL_ID` | `botcore/botcore/chat/slack_frontend.py`, `preprocessor/preprocess.py`, `scripts/ea-doctor.py`, `scripts/owner-io.sh` | `''` |
| `EA_SETUP_MX` | `scripts/install/setup_accounts.py` | `''` |
| `EA_SHELL_MODEL` | `scripts/ea-bot-shell.sh` |  |
| `EA_SLACK_CHANNEL_ID` | `botcore/botcore/chat/slack_frontend.py`, `deploy/docker/entrypoint.sh`, `deploy/macos/ea-service-run.sh`, `ea-chat-bot.py`, `preprocessor/chat_upload.py`, `preprocessor/chatbot/claude_run.py`, and 5 more | `''` |
| `EA_SLACK_CHANNEL_NAME` | `botcore/botcore/chat/slack_frontend.py`, `deploy/docker/entrypoint.sh`, `ea-chat-bot.py`, `preprocessor/chat_upload.py`, `scripts/ea-doctor.py`, `scripts/install/user_init.py`, and 1 more |  |
| `EA_SLACK_OWNER_ID` | `botcore/botcore/chat/slack_frontend.py`, `deploy/docker/entrypoint.sh`, `preprocessor/chat/__init__.py`, `preprocessor/chat_upload.py`, `preprocessor/owner_trust.py`, `scripts/dev/rename_names.py`, and 3 more | `''` |
| `EA_SRC` | `install.sh` |  |
| `EA_SSHD_CONFIG` | `deploy/ssh-deny-resident.sh` | `/etc/ssh/sshd_config` |
| `EA_SSHD_DROPIN_DIR` | `deploy/ssh-deny-resident.sh` | `/etc/ssh/sshd_config.d` |
| `EA_STATE_FILE` | `scripts/ea-resident-inner.sh` | `/home/ea-bot/.ea/state/resident-pane.json` |
| `EA_TOOL_GATEWAY_CONTEXT` | `preprocessor/tool_gateway.py` |  |
| `EA_TOOL_GATEWAY_DUMP` | `preprocessor/tool_gateway.py` |  |
| `EA_TOOL_GATEWAY_PORT` | `preprocessor/resident_netpolicy.py`, `preprocessor/tool_gateway.py` |  |
| `EA_TOOL_GATEWAY_THINKING` | `preprocessor/tool_gateway.py` | `''` |
| `EA_TREE` | `deploy/harden-permissions.sh`, `deploy/macos/install-services.sh` |  |
| `EA_TS_DIR` | `deploy/macos/resident-netpolicy-load.sh` | `/Library/Tailscale` |
| `EA_TS_SOCKETS` | `deploy/macos/resident-netpolicy-load.sh` | `/var/run/tailscaled.socket` |
| `EA_TURN_MODEL` | `preprocessor/antigravity_turn.py`, `preprocessor/chatbot/claude_run.py`, `preprocessor/codex_harness.py`, `preprocessor/codex_turn.py`, `preprocessor/mail_mediation.py`, `preprocessor/mail_mediator.py`, and 4 more | `''` |
| `EA_TZ` | `preprocessor/sched_thread_state.py` |  |
| `EA_USAGE_USER` | `preprocessor/claude_usage.py` | `'ea-bot'` |
| `EA_USER` | `deploy/install-overleaf-token.sh` | `ea-bot` |
| `EA_WORK_PURPOSE` | `preprocessor/item_work.py` |  |
| `EA_X` | `scripts/env_table.py` |  |
