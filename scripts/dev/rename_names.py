#!/usr/bin/env python3
"""The chat and Codex renames: names that say Slack for code that serves
every chat front end, and the Codex harness under its experiment's name.

Every change the renames make to the tree is a rule here, so the script
runs again after other pull requests merge: it renames what they added
under an old name and leaves finished work alone. Each family is one
commit. scripts/dev/names-inventory.md is the table of every name the
renames considered: renamed, kept, and why.

    python3 scripts/dev/rename_names.py list                   # the families and their rules
    python3 scripts/dev/rename_names.py count                  # each old name: matches left, in scope and in the tree
    python3 scripts/dev/rename_names.py apply                  # every family, in order
    python3 scripts/dev/rename_names.py apply --family codex_harness
    python3 scripts/dev/rename_names.py apply --paths ea-chat-bot.py   # one file, after a merge

After a merge conflict in a file the renames touch, take the other side's
version of the file and run `apply --paths <file>`.

Rules the script keeps:
  - A line that contains the words "old name" is never changed. A
    compatibility read, an alias or a note that names an old name on
    purpose carries those words on the same line.
  - Files that record history (CHANGELOG.md, changelog.d/, a dated audit),
    this script, the inventory, the compatibility tests and the shims at
    the old paths are left out.
  - A move runs once: when the new path exists and the old one is a shim,
    it is done. An old path that holds a whole module again (a merge took
    the other side) stops the run with what to do.
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

def _root() -> Path:
    """The checkout's top; this file's own tree where there is no git (a
    copy of the tree in a container)."""
    here = Path(__file__).resolve().parent
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, check=True, cwd=here).stdout.strip()
        return Path(top)
    except (OSError, subprocess.CalledProcessError):
        return here.parents[1]


ROOT = _root()

# Never rewritten: history, this script and its table, the tests of the old
# names, and the notifier test that runs the pre-migration module from git.
EXCLUDE = {
    "CHANGELOG.md",
    "docs/AUDIT-2026-09-06.md",
    "scripts/dev/rename_names.py",
    "scripts/dev/names-inventory.md",
    "tests/test_old_names.py",
    "tests/test_chat_notify.py",
}
EXCLUDE_PREFIXES = ("changelog.d/",)
SKIP_LINE = re.compile(r"old name", re.I)
SHIM_MARK = "kept so that a script, plugin or cron line"

SHIM_PY = '''"""The old name of {new}, kept so that a script, plugin or cron line
outside the repository that imports or runs it keeps working. New code
uses {new}."""
import os
import sys

if __name__ == "__main__":
    import runpy
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, _here)
    runpy.run_path(os.path.join(_here, "{new}.py"), run_name="__main__")
else:
    import importlib
    _package = __name__.rpartition(".")[0]
    sys.modules[__name__] = importlib.import_module(
        f"{{_package}}.{new}" if _package else "{new}")
'''

SHIM_SH = '''#!/usr/bin/env bash
# The old name of deploy/{new}, kept so that a script, plugin or cron line
# outside the repository that runs it keeps working. It runs the new
# script with the same arguments.
exec bash "$(dirname "${{BASH_SOURCE[0]}}")/{new}" "$@"
'''


@dataclass
class Word:
    """A regex replaced on every line it matches, in every file in scope
    (or only in `paths`, fnmatch patterns, when given)."""
    pattern: str
    repl: str
    paths: tuple[str, ...] = ()
    skip: tuple[str, ...] = ()

    def applies(self, path: str) -> bool:
        if any(fnmatch.fnmatch(path, p) for p in self.skip):
            return False
        return not self.paths or any(fnmatch.fnmatch(path, p) for p in self.paths)


@dataclass
class Exact:
    """One literal edit in one file, written against the text after the
    family's word rules. Done when `old` is gone and `new` is there."""
    path: str
    old: str
    new: str


@dataclass
class Move:
    old: str
    new: str
    shim: str = ""  # "py", "sh" or "" (no shim: a test file)


@dataclass
class Family:
    name: str
    summary: str
    moves: list[Move] = field(default_factory=list)
    words: list[Word] = field(default_factory=list)
    exact: list[Exact] = field(default_factory=list)
    # The old names `count` reports for this family (regexes).
    old_names: tuple[str, ...] = ()


def _h(text: str) -> str:
    """A rule text with its leading newline dropped (for readable triple quotes)."""
    return text[1:] if text.startswith("\n") else text


FAMILIES: list[Family] = [
    Family(
        "session_registry",
        "preprocessor/slack_sessions.py is the thread-to-session registry for every chat "
        "front end: preprocessor/session_registry.py. The registry file "
        "~/.ea/state/slack-sessions.json keeps its name.",
        moves=[Move("preprocessor/slack_sessions.py", "preprocessor/session_registry.py", "py"),
               Move("tests/test_slack_sessions.py", "tests/test_session_registry.py"),
               Move("tests/test_slack_sessions_boundary.py",
                    "tests/test_session_registry_boundary.py")],
        words=[Word(r"\bslack_sessions\b", "session_registry"),
               Word(r"\btest_slack_sessions(_boundary)?\b", r"test_session_registry\1")],
        exact=[
            Exact("preprocessor/session_registry.py",
                  '"""Per-Slack-thread Claude session registry.\n\nEach Slack thread maps to one '
                  'persistent Claude session:',
                  '"""Per-thread Claude session registry, for every chat front end.\n\nEach chat '
                  'thread maps to one persistent Claude session:'),
            Exact("preprocessor/session_registry.py",
                  'that makes it "a Slack thread\'s session" is a row here. `adopt()` writes\n'
                  'that row, so "adopt session <uuid>" in a Slack thread continues the shell',
                  'that makes it "a chat thread\'s session" is a row here. `adopt()` writes\n'
                  'that row, so "adopt session <uuid>" in a chat thread continues the shell'),
            Exact("preprocessor/session_registry.py",
                  'argparse.ArgumentParser(description="Slack thread <-> Claude session registry")',
                  'argparse.ArgumentParser(description="Chat thread <-> Claude session registry")'),
            Exact("preprocessor/session_registry.py",
                  'p.add_argument("--thread", required=True, help="Slack thread_ts")',
                  'p.add_argument("--thread", required=True, help="the thread key (thread_ts)")'),
            Exact("CONTRIBUTING.md",
                  "│   ├── session_registry.py      # thread-to-session registry",
                  "│   ├── session_registry.py    # thread-to-session registry"),
        ],
        old_names=(r"\bslack_sessions\b",),
    ),
    Family(
        "chat_outbox",
        "preprocessor/slack_outbox.py delivers the resident's files on every chat front end: "
        "preprocessor/chat_outbox.py. The outbox folder was always state/outbox/.",
        moves=[Move("preprocessor/slack_outbox.py", "preprocessor/chat_outbox.py", "py"),
               Move("tests/test_slack_outbox.py", "tests/test_chat_outbox.py")],
        words=[Word(r"\bslack_outbox\b", "chat_outbox"),
               Word(r"\btest_slack_outbox\b", "test_chat_outbox")],
        old_names=(r"\bslack_outbox\b",),
    ),
    Family(
        "chat_alerts",
        "preprocessor/slack_notifier.py holds the zero-token alerts over chat_notify, on every "
        "front end: preprocessor/chat_alerts.py, and post_to_slack is post_to_chat. The old "
        "module name stays as a shim and post_to_slack as an alias, for plugins.",
        moves=[Move("preprocessor/slack_notifier.py", "preprocessor/chat_alerts.py", "py")],
        words=[Word(r"\bslack_notifier\b", "chat_alerts"),
               Word(r"\bpost_to_slack\b", "post_to_chat"),
               Word(r"\bimport chat_alerts as slack\b", "import chat_alerts as alerts"),
               Word(r"\bslack\.(post_to_chat|notify_scheduling_requests|notify_priority_emails"
                    r"|health_channel_key|scheduling_channel_key)\b", r"alerts.\1")],
        exact=[
            Exact("preprocessor/chat_alerts.py", _h('''
"""
Slack notifier for EA preprocessor: the compatibility surface over
chat_notify.

Posts scheduling requests and priority alerts WITHOUT invoking Claude.
post_to_chat and scheduling_channel_key delegate to chat_notify, which
holds the quiet-hours gate and routes by the configured chat frontend
(Slack incoming webhooks, or the web chat when configured). Callers in
run-agent.sh, run-plugin.sh, quiet_hours, sentinel, calendar_reconciler
and the plugins keep importing this module unchanged.
'''), _h('''
"""
Chat alerts for the EA preprocessor, over chat_notify.

Posts scheduling requests and priority alerts WITHOUT invoking Claude.
post_to_chat and scheduling_channel_key delegate to chat_notify, which
holds the quiet-hours gate and routes by the configured chat frontend
(Slack incoming webhooks, or the web chat when configured). Callers:
run-agent.sh, run-plugin.sh, quiet_hours, sentinel, calendar_reconciler
and the plugins. slack_notifier, the old name of this module, is a shim
that plugins written before the rename still import.
''')),
            Exact("preprocessor/chat_alerts.py", _h('''
def scheduling_channel_key() -> str:
'''), _h('''
# The old name of post_to_chat: plugins and their skills still call it.
post_to_slack = post_to_chat  # old name


def scheduling_channel_key() -> str:
''')),
            # tests/test_chat_notify.py runs the pre-migration notifier from git
            # and keeps calling the old names, through the shim, on purpose.
            Exact("tests/test_chat_notify.py",
                  "    assert qh.slack_notifier.post_to_slack is slack_notifier.post_to_slack\n"
                  "    assert qh.slack_notifier.SPLIT_MARKER == chat_notify.SPLIT_MARKER",
                  "    assert qh.chat_alerts.post_to_chat is slack_notifier.post_to_slack\n"
                  "    assert qh.chat_alerts.SPLIT_MARKER == chat_notify.SPLIT_MARKER"),
            Exact("tests/test_chat_notify.py",
                  '    assert "post_to_slack" not in src and "chat_notify" not in src',
                  '    assert "post_to_chat" not in src and "post_to_slack" not in src\n'
                  '    assert "chat_notify" not in src'),
            Exact("run-agent.sh",
                  "# Capture Claude's output, then post it to Slack via chat_alerts.",
                  "# Capture Claude's output, then post it to the chat via chat_alerts."),
            Exact("docs/ARCHITECTURE.md",
                  "  gets on the configured platform. `chat_alerts.post_to_chat` is a\n"
                  "  shim over it, so `run-agent.sh`, `run-plugin.sh` and every plugin\n"
                  "  work unchanged.\n",
                  "  gets on the configured platform. `chat_alerts.post_to_chat` calls\n"
                  "  it for `run-agent.sh`, `run-plugin.sh` and the plugins;\n"
                  "  `slack_notifier`, the old name, is a shim that older plugins import.\n"),
            Exact("docs/ARCHITECTURE.md",
                  "  cron agents, plugins -> chat_alerts shim -> chat_notify",
                  "  cron agents, plugins -> chat_alerts         -> chat_notify"),
            Exact("docs/ARCHITECTURE.md",
                  "              chat_alerts.py            |             |             |",
                  "              chat_alerts.py               |             |             |"),
            Exact("docs/ARCHITECTURE.md",
                  "| `preprocessor/chat_alerts.py` | Shim over `chat_notify` (`post_to_chat`) |",
                  "| `preprocessor/chat_alerts.py` | The zero-token alerts over `chat_notify` "
                  "(`post_to_chat`); `slack_notifier.py`, the old name, is a shim |"),
        ],
        old_names=(r"\bslack_notifier\b", r"\bpost_to_slack\b"),
    ),
    Family(
        "chat_feature",
        "The mode flag `slack` means a chat front end of any kind: `chat`. `ea_config.py "
        "feature slack` still answers; HAS_SLACK and NEEDS_SLACK are HAS_CHAT and NEEDS_CHAT.",
        words=[Word(r"\bHAS_SLACK\b", "HAS_CHAT"),
               Word(r"\bNEEDS_SLACK\b", "NEEDS_CHAT"),
               Word(r"\bhas_slack\b", "has_chat", paths=("tests/test_fresh_install_path.py",)),
               Word(r"\bSLACK_(CHECK|MAINTENANCE)_ENTRIES\b", r"CHAT_\1_ENTRIES",
                    paths=("scripts/install/setup.sh",))],
        exact=[
            Exact("preprocessor/ea_config.py",
                  '# plugins. "collaborator" is "assistant" plus project rooms. The `slack`\n'
                  '# feature means a chat front end of any kind (`chat` is its CLI name).',
                  '# plugins. "collaborator" is "assistant" plus project rooms. The `chat`\n'
                  '# feature means a chat front end of any kind.'),
            Exact("preprocessor/ea_config.py",
                  '"reviewer":     {"slack": False,', '"reviewer":     {"chat": False, '),
            Exact("preprocessor/ea_config.py",
                  '"assistant":    {"slack": True, ', '"assistant":    {"chat": True,  '),
            Exact("preprocessor/ea_config.py",
                  '"collaborator": {"slack": True, ', '"collaborator": {"chat": True,  '),
            Exact("preprocessor/ea_config.py",
                  'if PROFILE_FEATURES[before]["slack"] != PROFILE_FEATURES[mode]["slack"]:',
                  'if PROFILE_FEATURES[before]["chat"] != PROFILE_FEATURES[mode]["chat"]:'),
            Exact("preprocessor/ea_config.py",
                  '    # "chat" is the platform-neutral name for the "slack" feature.\n'
                  '    p.add_argument("name", choices=sorted([*PROFILE_FEATURES["collaborator"], "chat"]))',
                  '    # "slack" is the old name of the "chat" feature, still accepted.\n'
                  '    p.add_argument("name", choices=sorted([*PROFILE_FEATURES["collaborator"], "slack"]))'),
            Exact("preprocessor/ea_config.py",
                  '    name = "slack" if a.name == "chat" else a.name',
                  '    name = "chat" if a.name == "slack" else a.name  # the old name'),
            Exact("preprocessor/install_overlay.py",
                  '    if not features["slack"]:', '    if not features["chat"]:'),
            Exact("preprocessor/owner_trust.py",
                  'return not ea_config.PROFILE_FEATURES.get(profile, {}).get("slack", True)',
                  'return not ea_config.PROFILE_FEATURES.get(profile, {}).get("chat", True)'),
            Exact("preprocessor/remote_digests.py",
                  'return bool(ea_config.profile_features()["slack"])',
                  'return bool(ea_config.profile_features()["chat"])'),
            Exact("preprocessor/usage_tips.py",
                  'profile_features(config_path=config_file(ea_dir)).get("slack"))',
                  'profile_features(config_path=config_file(ea_dir)).get("chat"))'),
            Exact("deploy/docker/crontab.py",
                  'if ea_config.PROFILE_FEATURES[mode]["slack"]:',
                  'if ea_config.PROFILE_FEATURES[mode]["chat"]:'),
            Exact("scripts/ea-doctor.py",
                  'features = {"slack": profile != "reviewer", "buttons": profile != "reviewer"}\n'
                  '    NEEDS_CHAT = bool(features["slack"])',
                  'features = {"chat": profile != "reviewer", "buttons": profile != "reviewer"}\n'
                  '    NEEDS_CHAT = bool(features["chat"])'),
            Exact("tests/test_chat_types.py", _h('''
def test_feature_chat_aliases_slack(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["ea_config.py", "feature", "chat"])
    monkeypatch.setattr(ea_config, "profile_features",
                        lambda *a, **k: {"slack": False, "buttons": True})
    assert ea_config._main() == 1
    monkeypatch.setattr(ea_config, "profile_features",
                        lambda *a, **k: {"slack": True, "buttons": False})
    assert ea_config._main() == 0
'''), _h('''
@pytest.mark.parametrize("name", ["chat", "slack"])
def test_feature_slack_aliases_chat(monkeypatch, name):
    monkeypatch.setattr(sys, "argv", ["ea_config.py", "feature", name])
    monkeypatch.setattr(ea_config, "profile_features",
                        lambda *a, **k: {"chat": False, "buttons": True})
    assert ea_config._main() == 1
    monkeypatch.setattr(ea_config, "profile_features",
                        lambda *a, **k: {"chat": True, "buttons": False})
    assert ea_config._main() == 0
''')),
            Exact("tests/test_profiles.py",
                  'json.loads(run("features", "--profile", "email").stdout)["slack"] is False',
                  'json.loads(run("features", "--profile", "email").stdout)["chat"] is False'),
            Exact("docs/ARCHITECTURE.md",
                  "session rooms). `PROFILE_FEATURES` holds the flags; `slack` means any\n"
                  "chat front end (`chat` on the CLI). A stored name without",
                  "session rooms). `PROFILE_FEATURES` holds the flags; `chat` means any\n"
                  "chat front end (`feature slack` on the CLI still answers). A stored name without"),
            Exact("docs/ARCHITECTURE.md",
                  "`.env`. `ea_config feature chat` is an alias of `feature slack`. The",
                  "`.env`. `ea_config feature slack` is an alias of `feature chat`. The"),
            Exact("docs/SETUP.md",
                  "`preprocessor/ea_config.py`; `chat` is the CLI name of the `slack` flag,\n"
                  "which means any chat front end):",
                  "`preprocessor/ea_config.py`; the `chat` flag means any chat front end):"),
        ],
        old_names=(r"\bHAS_SLACK\b", r"\bNEEDS_SLACK\b", r'PROFILE_FEATURES\[\w+\]\["slack"\]',
                   r'features\["slack"\]'),
    ),
    Family(
        "briefing_keys",
        "The briefing JSON's chat keys: recent_slack_messages is recent_chat_messages and an "
        "item's mentioned_in_slack is mentioned_in_chat (in_chat in the remote planner's "
        "candidates). The prompts that read them change with them; a briefing written before "
        "the rename still reads.",
        words=[Word(r"\brecent_slack_messages\b", "recent_chat_messages"),
               Word(r"\bmentioned_in_slack\b", "mentioned_in_chat"),
               Word(r"\bannotate_slack_mentions\b", "annotate_chat_mentions"),
               Word(r"\bin_slack\b", "in_chat",
                    paths=("preprocessor/remote_briefing.py", "tests/test_remote_briefing.py")),
               Word(r"\bslack_(summary|messages|48h)\b", r"chat_\1",
                    paths=("preprocessor/preprocess.py",))],
        exact=[
            Exact("preprocessor/remote_briefing.py",
                  '"in_chat": bool(it.get("mentioned_in_chat")),',
                  '"in_chat": bool(it.get("mentioned_in_chat") or it.get("mentioned_in_slack")),'
                  '  # the old name too: a briefing written before the rename'),
            Exact("preprocessor/preprocess.py",
                  "# Slack mention reconciliation\n",
                  "# Chat mention reconciliation\n"),
            Exact("preprocessor/preprocess.py",
                  '    """Tag briefing items already being discussed in the EA Slack channel.',
                  '    """Tag briefing items already being discussed in the EA channel.'),
            Exact("preprocessor/preprocess.py",
                  '    briefing can say "already in play in Slack" instead of re-raising."""',
                  '    briefing can say "already in play in the chat" instead of re-raising."""'),
            Exact("preprocessor/preprocess.py",
                  'reasons.append("already discussed in Slack")',
                  'reasons.append("already discussed in the EA channel")'),
            Exact("preprocessor/preprocess.py",
                  "print(f\"  Slack channel: {chat_summary['message_count']} messages \"",
                  "print(f\"  EA channel: {chat_summary['message_count']} messages \""),
            Exact("preprocessor/preprocess.py",
                  'print(f"  Slack reader: failed ({e}), continuing without", file=sys.stderr)',
                  'print(f"  chat reader: failed ({e}), continuing without", file=sys.stderr)'),
            Exact("preprocessor/preprocess.py",
                  'print(f"  Slack reconciliation: tagged {n_tagged} item(s) already "\n'
                  '              f"in play in Slack", file=sys.stderr)',
                  'print(f"  chat reconciliation: tagged {n_tagged} item(s) already "\n'
                  '              f"in play in the chat", file=sys.stderr)'),
        ],
        old_names=(r"\brecent_slack_messages\b", r"\bmentioned_in_slack\b",
                   r"\bannotate_slack_mentions\b"),
    ),
    Family(
        "owner_user_id",
        "The bot's OWNER_SLACK_USER_ID is the owner's id on every front end "
        "(FRONTEND.owner_id): OWNER_USER_ID. The EA_SLACK_OWNER_ID setting keeps its name.",
        words=[Word(r"\bOWNER_SLACK_USER_ID\b", "OWNER_USER_ID")],
        old_names=(r"\bOWNER_SLACK_USER_ID\b",),
    ),
    Family(
        "codex_harness",
        "preprocessor/codex_ghost.py is the production Codex harness (a lane and a chat turn "
        "on Codex) as well as the ghost arm: preprocessor/codex_harness.py, and "
        "deploy/enable-codex-ghost.sh is deploy/enable-codex.sh. Both old paths stay as "
        "shims; the owner-private store codex-ghost/ and the ghost.codex key keep their names.",
        moves=[Move("preprocessor/codex_ghost.py", "preprocessor/codex_harness.py", "py"),
               Move("tests/test_codex_ghost.py", "tests/test_codex_harness.py"),
               Move("deploy/enable-codex-ghost.sh", "deploy/enable-codex.sh", "sh")],
        words=[Word(r"\bcodex_ghost\b", "codex_harness"),
               Word(r"\btest_codex_ghost\b", "test_codex_harness"),
               Word(r"\benable-codex-ghost\.sh\b", "enable-codex.sh")],
        exact=[
            Exact("preprocessor/codex_harness.py", _h('''
"""The Codex ghost arm: OpenAI's Codex CLI answers the work the production
Claude lanes do, beside them, with nothing posted and nothing written.

Claude stays the workhorse. For a window of days the owner opens
(`codex_harness.py start --days 7`), every finished turn of the covered
kinds is replayed on `codex exec`:
'''), _h('''
"""The Codex harness: what runs the EA's work on OpenAI's Codex CLI, as
the resident.

  live    a briefing lane on Codex for real (`run-lane --live`, which
          run-agent.sh runs with EA_HARNESS=codex), and what a chat turn on
          Codex takes from here (codex_turn): the resident's environment,
          the scratch roots, the temp dir and the prompt suffix;
  ghost   the ghost arm: Codex answers the work the production Claude
          lanes do, beside them, with nothing posted and nothing written.

The rest of this note is the ghost arm. Claude stays the workhorse. For
a window of days the owner opens (`codex_harness.py start --days 7`),
every finished turn of the covered kinds is replayed on `codex exec`:
''')),
            Exact("preprocessor/mail_mediator.py",
                  "# A Codex ghost run (codex_harness.py) may read;",
                  "# A Codex ghost run (the ghost arm in codex_harness.py) may read;"),
            Exact(".githooks/post-commit",
                  "codex_harness is the\n    # ghost rule the mediator imports on first use,",
                  "codex_harness holds\n    # the ghost rule the mediator imports on first use,"),
            Exact("deploy/enable-codex.sh",
                  "# Give the resident (ea-bot) its own Codex CLI and login, for the Codex\n"
                  "# ghost arm (docs/codex-harness.md, \"The ghost arm\"). Run as the owner,",
                  "# Give the resident (ea-bot) its own Codex CLI and login, for the Codex\n"
                  "# harness (docs/codex-harness.md): a lane or a chat turn on Codex, and the\n"
                  "# ghost arm. Run as the owner,"),
            Exact("deploy/enable-codex.sh",
                  "# Written by deploy/enable-codex.sh. The ghost arm runs codex exec\n",
                  "# Written by deploy/enable-codex.sh. The Codex harness runs codex exec\n"),
            Exact("deploy/enable-codex.sh",
                  'echo "[codex] done. The ghost arm: python3 preprocessor/codex_harness.py status"',
                  'echo "[codex] done. The harness: python3 preprocessor/codex_harness.py status"'),
            Exact("docs/ARCHITECTURE.md",
                  "| `preprocessor/codex_harness.py` | The Codex ghost arm: a window",
                  "| `preprocessor/codex_harness.py` | The Codex harness: a lane on Codex for "
                  "real (`run_lane_live`) and the resident environment, scratch roots and prompt "
                  "suffix a chat turn on Codex uses; and the ghost arm: a window"),
        ],
        old_names=(r"\bcodex_ghost\b", r"\benable-codex-ghost\.sh\b"),
    ),
    Family(
        "prose",
        "Words a person or the model reads that say Slack for the chat: \"the Slack bot\" is "
        "the chat bot, doc headings, and the log, tool and index lines that are the same on "
        "every front end.",
        words=[Word(r"\bSlack bot\b(?! [Tt]oken)", "chat bot",
                    skip=("deploy/rename-chat-bot.sh",)),
               Word(r"\bSlack Bot\b(?! Token)", "Chat Bot",
                    skip=("deploy/rename-chat-bot.sh",))],
        exact=[
            Exact("docs/RUNBOOK.md", "## 4. Briefing ran but never reached Slack",
                  "## 4. Briefing ran but never reached the chat"),
            Exact("docs/SCHEDULING.md", "## Scheduler trace (the Slack guidepost)",
                  "## Scheduler trace (the chat guidepost)"),
            Exact("preprocessor/prompt_logic.py",
                  "Pure-logic functions with no filesystem or Slack dependencies.",
                  "Pure-logic functions with no filesystem or chat front end dependencies."),
            Exact("preprocessor/session_index.py",
                  'where = f"Slack thread {title!r}" if title else f"Slack thread {thread[\'thread_ts\']}"',
                  'where = f"chat thread {title!r}" if title else f"chat thread {thread[\'thread_ts\']}"'),
            Exact("preprocessor/session_index.py",
                  'where = "the EA resident (Slack, main channel)"',
                  'where = "the EA resident (main channel)"'),
            Exact("preprocessor/session_index.py",
                  'where = "bot dispatch (a Slack turn or a cron agent)"',
                  'where = "bot dispatch (a chat turn or a cron agent)"'),
            Exact("tests/test_session_index.py",
                  "t[\"where\"] == \"Slack thread 'Draft a reply to Sol'\"",
                  "t[\"where\"] == \"chat thread 'Draft a reply to Sol'\""),
            Exact("tests/test_session_index.py",
                  "assert \"Slack thread 'Draft a reply to Sol'\" in text",
                  "assert \"chat thread 'Draft a reply to Sol'\" in text"),
            Exact("scripts/ea-bot-shell.sh",
                  'THREAD_TS="${2:?--thread needs a Slack thread_ts}"',
                  'THREAD_TS="${2:?--thread needs a thread key (thread_ts)}"'),
            Exact("scripts/ea-bot-shell.sh",
                  'echo "  in Slack, in any thread:  adopt session $SESSION_ID"\n'
                  '    echo "  as its own Slack room:    open a channel for session $SESSION_ID',
                  'echo "  in the chat, any thread:  adopt session $SESSION_ID"\n'
                  '    echo "  as its own room:          open a channel for session $SESSION_ID'),
            Exact("run-agent.sh",
                  'log "Preprocessor-only mode: posting notifications to Slack"',
                  'log "Preprocessor-only mode: posting notifications to the chat"'),
            Exact("run-agent.sh",
                  'log "Posted to Slack." || log "Report delivered as a file."',
                  'log "Posted to the chat." || log "Report delivered as a file."'),
            Exact("run-agent.sh",
                  'log "ERROR: Slack post FAILED — sentinel will alert."',
                  'log "ERROR: chat post FAILED; sentinel will alert."'),
            Exact("run-agent.sh",
                  '# tested below and the "Slack post FAILED" branch is unreachable.',
                  '# tested below and the "chat post FAILED" branch is unreachable.'),
            Exact("run-plugin.sh", 'log "Skipping Claude invocation and Slack post."',
                  'log "Skipping Claude invocation and chat post."'),
            Exact("run-plugin.sh", 'log "Empty output; skipping Slack post (no-op run)."',
                  'log "Empty output; skipping chat post (no-op run)."'),
            Exact("run-plugin.sh",
                  'log "Skipping Slack post of malformed output; posting :warning: instead."',
                  'log "Skipping chat post of malformed output; posting :warning: instead."'),
            Exact("run-plugin.sh", "log \"Posting to Slack channel '$CHANNEL_KEY'...\"",
                  "log \"Posting to chat channel '$CHANNEL_KEY'...\""),
            Exact("run-plugin.sh",
                  'log "Slack post failed (rc=$POST_RC); leaving $PENDING_STATE in place for retry."',
                  'log "Chat post failed (rc=$POST_RC); leaving $PENDING_STATE in place for retry."'),
            Exact("run-plugin.sh", "# Step 6: Post to Slack via chat_alerts",
                  "# Step 6: Post to the chat via chat_alerts"),
            Exact("preprocessor/sentinel.py",
                  '"morning briefing RAN today but the Slack post never "',
                  '"morning briefing RAN today but the chat post never "'),
            Exact("preprocessor/graph_actions.py",
                  '"Post the reschedule details to Slack and wait for user approval."',
                  '"Post the reschedule details to the chat and wait for user approval."'),
            Exact("preprocessor/graph_actions.py",
                  '"Post the event details to Slack and wait for user approval."',
                  '"Post the event details to the chat and wait for user approval."'),
            Exact("preprocessor/graph_actions.py",
                  '"Post the draft preview to Slack and wait for user approval. "',
                  '"Post the draft preview to the chat and wait for user approval. "'),
            Exact("preprocessor/graph_actions.py",
                  '"Post the draft preview to Slack and wait for user approval.",',
                  '"Post the draft preview to the chat and wait for user approval.",'),
            Exact("preprocessor/graph_actions.py",
                  'p.add_argument("--description", default="", help="Human label for Slack")',
                  'p.add_argument("--description", default="", help="Human label for the chat")'),
            Exact("preprocessor/graph_client.py",
                  "Calendar event creation requires Slack approval.",
                  "Calendar event creation requires the user's approval in the chat."),
            Exact("preprocessor/scheduled_sends.py", '"after a Slack approval."',
                  '"after an approval in the chat."'),
            Exact("preprocessor/mail_mediation.py", "    run only owner-side after a Slack button.\n",
                  "    run only owner-side after a button in the chat.\n"),
            Exact("preprocessor/mail_mediation.py",
                  'f"owner-side after a Slack button. Create the draft/event and the "',
                  'f"owner-side after a button in the chat. Create the draft/event and the "'),
            Exact("preprocessor/ea_config.py",
                  '"""Master switch. When False, cron agents and Slack Claude calls pause."""',
                  '"""Master switch. When False, cron agents and chat Claude calls pause."""'),
        ],
        old_names=(r"\bSlack bot\b(?! [Tt]oken)",),
    ),
]
BY_NAME = {f.name: f for f in FAMILIES}


# ── the tree ───────────────────────────────────────────────────────────

def _git(*args: str, check: bool = True) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                          check=check).stdout


def tracked() -> list[str]:
    return [p for p in _git("ls-files", "-z").split("\0") if p]


def shim_paths() -> set[str]:
    return {m.old for f in FAMILIES for m in f.moves if m.shim}


def in_scope(path: str) -> bool:
    if path in EXCLUDE or path.startswith(EXCLUDE_PREFIXES) or path in shim_paths():
        return False
    return (ROOT / path).is_file() and not (ROOT / path).is_symlink()


def read_text(path: str) -> str | None:
    try:
        data = (ROOT / path).read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def is_shim(path: str) -> bool:
    text = read_text(path)
    return text is not None and SHIM_MARK in text


# ── apply ──────────────────────────────────────────────────────────────

class Stop(Exception):
    pass


def do_moves(fam: Family, log: list[str]) -> None:
    for m in fam.moves:
        old, new = ROOT / m.old, ROOT / m.new
        if new.exists() and (not old.exists() or is_shim(m.old)):
            continue
        if new.exists() and old.exists():
            raise Stop(f"{m.old} holds a whole file and {m.new} exists: a merge took the "
                       f"other side's {m.old}. Carry its changes into {m.new} "
                       f"(git diff <base> -- {m.old}), then run again.")
        if not old.exists():
            log.append(f"  move {m.old}: not in the tree, skipped")
            continue
        mode = old.stat().st_mode
        _git("mv", m.old, m.new)
        log.append(f"  moved {m.old} -> {m.new}")
        if m.shim:
            text = (SHIM_PY if m.shim == "py" else SHIM_SH).format(
                new=Path(m.new).stem if m.shim == "py" else Path(m.new).name)
            old.write_text(text)
            os.chmod(old, stat.S_IMODE(mode))
            _git("add", m.old)
            log.append(f"  shim {m.old}")


# A name right after an escape in a string literal ("\nHAS_SLACK=0") has
# no word boundary before it; a rule that starts at one also starts there.
ESCAPE_EDGE = r"(?:\b|(?<=\\[nt]))"


def _compile(pattern: str) -> re.Pattern:
    if pattern.startswith(r"\b"):
        pattern = ESCAPE_EDGE + pattern[2:]
    return re.compile(pattern)


def rewrite(text: str, words: list[Word], path: str) -> tuple[str, int]:
    rules = [(_compile(w.pattern), w.repl) for w in words if w.applies(path)]
    if not rules:
        return text, 0
    n = 0
    out = []
    for line in text.splitlines(keepends=True):
        if not SKIP_LINE.search(line):
            for rx, repl in rules:
                line, k = rx.subn(repl, line)
                n += k
        out.append(line)
    return "".join(out), n


def do_words(fam: Family, paths: list[str], log: list[str]) -> None:
    for path in paths:
        if not in_scope(path):
            continue
        text = read_text(path)
        if text is None:
            continue
        new, n = rewrite(text, fam.words, path)
        if n:
            (ROOT / path).write_text(new)
            log.append(f"  {n:4d}  {path}")


def do_exact(fam: Family, paths: list[str] | None, log: list[str]) -> list[str]:
    stale = []
    for e in fam.exact:
        if paths is not None and e.path not in paths:
            continue
        text = read_text(e.path) if (ROOT / e.path).is_file() else None
        if text is None:
            stale.append(f"{e.path}: not in the tree")
            continue
        if e.new in text:
            continue
        if e.old in text:
            if text.count(e.old) > 1:
                stale.append(f"{e.path}: the text to change is there {text.count(e.old)} times")
                continue
            (ROOT / e.path).write_text(text.replace(e.old, e.new))
            log.append(f"  edit  {e.path}: {e.new.strip().splitlines()[0][:70]}")
        else:
            stale.append(f"{e.path}: neither the old text nor the new: "
                         f"{e.old.strip().splitlines()[0][:70]}")
    return stale


def apply(families: list[Family], paths: list[str] | None) -> int:
    rc = 0
    for fam in families:
        log: list[str] = []
        try:
            if paths is None:
                do_moves(fam, log)
            do_words(fam, paths if paths is not None else tracked(), log)
            stale = do_exact(fam, paths, log)
        except Stop as e:
            print(f"{fam.name}: stopped. {e}", file=sys.stderr)
            return 3
        print(f"{fam.name}: {len(log)} change(s)")
        for line in log:
            print(line)
        for s in stale:
            print(f"  NOT APPLIED  {s}", file=sys.stderr)
            rc = 1
    return rc


# ── count and list ─────────────────────────────────────────────────────

def count(families: list[Family]) -> None:
    files = tracked()
    texts = {p: read_text(p) for p in files}
    print(f"{'family':18} {'old name':44} {'in scope':>8} {'tree':>6}")
    for fam in families:
        for name in fam.old_names:
            rx = _compile(name)
            scope = tree = 0
            for p, t in texts.items():
                if t is None:
                    continue
                k = len(rx.findall(t))
                tree += k
                if k and in_scope(p):
                    scope += sum(len(rx.findall(ln)) for ln in t.splitlines()
                                 if not SKIP_LINE.search(ln))
            print(f"{fam.name:18} {name:44} {scope:8d} {tree:6d}")


def list_families(families: list[Family]) -> None:
    for fam in families:
        print(f"{fam.name}: {fam.summary}")
        for m in fam.moves:
            print(f"  move  {m.old} -> {m.new}" + (f" (shim at the old path)" if m.shim else ""))
        for w in fam.words:
            where = f"  [only {', '.join(w.paths)}]" if w.paths else ""
            print(f"  word  {w.pattern} -> {w.repl}{where}")
        for e in fam.exact:
            print(f"  edit  {e.path}: {e.new.strip().splitlines()[0][:80]}")
        print()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "count", "apply"):
        p = sub.add_parser(name)
        p.add_argument("--family", action="append", choices=list(BY_NAME),
                       help="this family only (repeat for more); default: all, in order")
        if name == "apply":
            p.add_argument("--paths", nargs="+", help="these files only (no moves)")
    a = ap.parse_args()
    fams = [BY_NAME[n] for n in a.family] if a.family else FAMILIES
    if a.cmd == "list":
        list_families(fams)
        return 0
    if a.cmd == "count":
        count(fams)
        return 0
    return apply(fams, a.paths)


if __name__ == "__main__":
    raise SystemExit(main())
