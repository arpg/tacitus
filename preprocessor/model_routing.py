#!/usr/bin/env python3
"""Model routing: which model does each task, from one owner-private table.

docs/llm-lanes.md section 1.1. The table names a task the way the owner
thinks of it and gives it one of three values:

  local   the owner's own OpenAI-compatible endpoint (remote-llm.json,
          remote_llm.py); with no endpoint set up the task reads hosted,
          as `@local` does in chat;
  hosted  a hosted model: Claude, or Codex where the task has a Codex
          route (the `hosted` map below);
  auto    the remote layer's switches and the tiers block decide, as they
          did before the table. Every task but `review` and `thread_state`
          defaults to auto.

Which hosted model a task uses, whenever it runs hosted (by its value or
by auto), is one switch with overrides: `hosted_default` (`claude` or
`codex`) for every task, and the block's `hosted` map for a task the
owner set apart (`hosted_map`). A model is a choice only for the tasks
its entry in ea_config.HOSTED_MODELS lists. Codex takes `chat` and
`scheduling`, whose lanes then run on the `codex` tier (model_tiers.resolve
puts the choice over the tiers block); `briefing`, `audit` and `digests`,
whose Claude lane run-agent.sh then hands to Codex (`harness`); and
`tagging`, `thread_state` and `review`, whose tool-less calls hosted_text
makes on Codex with every tool off. `mail` hosted is the gate off and
`drafting` hosted is the turn's own model, so neither has a choice of
its own (TURN_TASKS): `show` and the screen say "the model that runs the
turn" for them.
With no switch set and no override, a task runs where it ran before the
switch: the chat and scheduling lanes' tiers block, Claude for the rest.

Which hosted models are set up on this computer is one answer, `set_up`:
the program is where the resident's turns find it and its login was made,
or setup's own record says so (`<private_dir>/models-set-up.json`,
`mark_set_up`). Every choice here is made among those: a model that is
not set up is never picked, never fallen back to (`fallback`) and refused
in a save. A sign-in that failed or a plan at its limit is not in the
answer: such a model stays set up, its turn fails, and the owner reads
which model it was and what to do. With no record the computer answers.

The policy code never names a hosted model: it asks `is_hosted`,
`is_local`, `is_base` or `for_model` here, so the next hosted model is
one entry in ea_config.HOSTED_MODELS and its harness.

`thread_state` (the web chat's conversation states, docs/webchat-state.md)
has no switch of its own and defaults to local: `local` runs it on the
local model when one is set up, and `auto` too, with the hosted model
taking the threads left when the local model does not answer; with none
set up, or with `hosted`, the hosted model judges them, one call a tick
(web_thread_state.py).

Each lane asks at its own decision point: `local()` for the switches a
lane reads from remote-llm.json, `mail_mode()` and `scheduling_mode()`
inside remote_llm.mode(), and `lane_route()` inside model_tiers.resolve.
The table never turns on a lane the endpoint cannot serve, and never
passes a ghost-week gate: `local` on scheduling acts through the tier
lane default (the tool gateway, every write checked by the hosted
backstop), not through `scheduling enforce`. Two floors sit under every
value:

  stakes  `review` (the briefing's pre-send review, the nightly ledger
          reconcile, the backstop on local scheduling writes, the
          hand-offs from the briefings and the audit) is hosted only. In
          chat and scheduling turns the per-message stakes rule
          (model_tiers.STAKES_RE) sits over a `local` value as it sits
          over a lane default, and the briefing's rails stay in
          remote_briefing.
  keep    `mail`, `tagging` and `digests` read new mail in an owner
          process, so `hosted` there would hand kept mail to a hosted
          model (Claude or Codex).
          While the keep list (`keep_from_frontier` in remote-llm.json,
          read under its old name `keep_from_anthropic` too) keeps
          anything (a domain, an address, or the admissions rule, on
          unless set false), `hosted` reads `auto` and saving it is
          refused. Every privacy decision keys on the model's class
          (`is_hosted`), never on its name.

The table is <private_dir>/routing.json (0600), read by
ea_config.get_routing in owner processes and written by `save`: the web
chat's Settings screen (WebSettings) and `set` below. Each change is one
line in the remote-llm store's routing-changes.jsonl: when, through what
(`via`), what changed, and for a web save the credential that signed the
request in (`cookie` or `header`) and, on a relayed request, the device.

Two voices. What the Settings screen, the `routing` chat command and
`show` print is in plain words for the owner: a label and a line per
task, why it runs where it runs, the floors and every refusal, with no
term of the code (tests/plain_words.py holds the words they never use).
`show --verbose` and the doctor keep the technical voice: the switches,
the lanes and the local model's last error. The task keys are the same
in both, in the config and on the command line.

CLI (as the owner):
    model_routing.py show [--json] [--verbose]  the hosted model, then each task: the value,
                                                its hosted model (default or override), the
                                                model it runs on now, why
    model_routing.py set-hosted claude|codex    the switch: every task without an override
    model_routing.py set-hosted <m> --task <t>  an override for one task
    model_routing.py set-hosted --clear-task <t> [--clear-task <t2>]
                                                the task follows the switch again
    model_routing.py set <task> <value>         write one task (validated, 0600): local,
                                                hosted or auto, or claude or codex for its
                                                hosted model (an override)
    model_routing.py preset list                the built-in presets and the saved ones
    model_routing.py preset apply <name>        write the preset's tasks, switch and overrides
    model_routing.py preset save <name> [--note <text>]
                                                keep the table in force under a name
    model_routing.py harness --agent <agent>    claude or codex: where run-agent.sh runs
                                                the agent's Claude lane; exit 3 with the
                                                reason when no model set up can run it
    model_routing.py set-up [--json]            the hosted models set up on this computer
    model_routing.py set-up --add <m> | --remove <m> | --look <m>
                                                record one as set up, or as not set up, or
                                                drop its record so the computer answers
    model_routing.py needs <m>                  exit 0 when it is set up, else 3 with why

The chat floor. While ea-config's `local_chat_ready` is false, `chat` and
`scheduling` never run on the owner's own model: `set chat local` and a
preset that names it are refused with LOCAL_CHAT_NOTE, the screen and
`show` say "not yet" on those rows, and model_tiers.resolve moves any
local pick on their lanes (the table, a lane default, an A/B draw, an
`@local` tag, a `use local` pin) to the hosted model with `floor:
"local_chat"`. The scheduling agent's `enforce` reads `shadow` under it.

Presets, the owner's stash of settings: the built-ins (BUILTIN_PRESETS,
defined here and never written) and the ones `preset save` keeps under
`presets` in routing.json. `apply` writes a preset's task values and its
switch (a preset without one leaves the switch as it is) and keeps the
per-task overrides only where the preset names them.

The simple view (simple_view, the page's `simple`). The Settings screen
opens on the switch alone, and everything above sits under Advanced. A
pick there saves `hosted_default` alone, so it never moves a task on the
owner's own model or a task with an override; while one exists the view
says so in one line. With exactly one hosted model ready (hosted_ready)
the view names it in place of the choice.
"""
from __future__ import annotations

import functools
import json
import os
import re
import shlex
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brand as _brand  # noqa: E402
import ea_config as _ea_config  # noqa: E402

VALUES = _ea_config.ROUTING_VALUES
FLOORS = _ea_config.ROUTING_FLOORS
HOSTED = _ea_config.ROUTING_HOSTED
CODEX_TASKS = _ea_config.ROUTING_CODEX_TASKS
REGISTRY = _ea_config.HOSTED_MODELS
BASE = _ea_config.HOSTED_BASE
KEEP_FLOORED = ("mail", "tagging", "digests")
CHANGES = "routing-changes.jsonl"
MODEL_NAMES = {k: m["name"] for k, m in REGISTRY.items()}
# In a save's `hosted` map, this value drops the task's override: the task
# follows the switch again.
FOLLOW = "default"
# The cron agents whose Claude lane is a task's hosted part: run-agent.sh
# asks `harness` before it starts one.
AGENT_TASK = {"morning-briefing": "briefing", "afternoon-catchup": "briefing",
              "weekly-audit": "audit", "list-digest": "digests", "admissions-digest": "digests"}
# (label, one line on what the task does) in plain words, in the order
# the screen shows. The screen says "your own model" for local and names
# the hosted model (Claude or Codex) for hosted.
TASKS = {
    "mail": ("Reading your mail",
             "Reads each new message and notes what it asks for, by when and from whom."),
    "tagging": ("Sorting mail", "Puts Outlook categories on new mail."),
    "drafting": ("Writing replies", "Writes email replies in your voice. Letters always come from a hosted model."),
    "digests": ("Mail digests", "Sums up mailing-list and admissions mail in short digests."),
    "briefing": ("Your briefing",
                 "Writes your morning briefing and the afternoon update. Hard items go to a hosted model."),
    "audit": ("The weekly check",
              "Goes over everything still open each Sunday. Flagged items go to a hosted model."),
    "scheduling": ("Finding meeting times",
                   "Answers meeting requests and finds times. "
                   "A hosted model checks every draft and invite your own model makes."),
    "chat": ("Talking with you",
             "Answers you in the chat. A message about money, a contract, a dean or a decline "
             "never goes to your own model."),
    "thread_state": ("Noticing what needs you",
                     "Decides which conversations need you, which wait on someone else "
                     "and which are done."),
    "review": ("Checking its own work",
               "Checks that briefing items are still open, goes over your open items each night "
               "and checks the drafts and invites your own model makes for meetings."),
}
# What each task does in the code's terms (`show --verbose`; the docs).
TECH = {
    "mail": "Reads each new message into a record: its class, ask, deadline and people.",
    "tagging": "Puts Outlook categories on new mail.",
    "drafting": "Writes email bodies in your voice from the brief. Letters stay on the hosted model.",
    "digests": "Reads mailing-list and admissions mail into the digests.",
    "briefing": "Writes the morning briefing and the afternoon update. Hard items go to the hosted model.",
    "audit": "Writes the weekly audit. Flagged items go to the hosted model.",
    "scheduling": "Answers the scheduling channel and the proactive scheduler. "
                  "The hosted model checks each local write.",
    "chat": "Answers you in topics, rooms and the DM. A message about money, a contract, "
            "a dean or a decline goes to the hosted model.",
    "thread_state": "Reads a web chat thread the rules cannot settle and says if it needs you, "
                    "waits or is done. Without a local model the hosted model reads it.",
    "review": "Checks each briefing before it goes out, reconciles the ledger each night "
              "and reviews local scheduling writes.",
}
assert tuple(TASKS) == tuple(TECH) == _ea_config.ROUTING_TASKS
# The floors' lines under a row: (plain, technical).
STAKES_FLOOR = ("Always Claude or Codex: these are judgment calls.",
                "Stakes floor: these are judgment calls, so only a hosted model does them.")
KEEP_FLOOR = ("Claude and Codex are off here while you keep some mail away from hosted models "
              "(a domain, an address or admissions mail), so that mail never reaches them.",
              "Keep floor: hosted is not available while the keep list keeps anything "
              "(a domain, an address or the admissions rule), because mail it keeps "
              "must not reach a hosted model.")
# The same lines on an install whose admissions switch is off: the keep
# list's admissions rule still counts there, named as a kind of mail.
KEEP_FLOOR_NO_ADMISSIONS = (
    "Claude and Codex are off here while you keep some mail away from hosted models "
    "(a domain, an address or a kind of mail), so that mail never reaches them.",
    "Keep floor: hosted is not available while the keep list keeps anything "
    "(a domain, an address or a mail rule), because mail it keeps "
    "must not reach a hosted model.")


DIGESTS_NO_ADMISSIONS = ("Sums up mailing-list mail in short digests.",
                         "Reads mailing-list mail into the digests.")


# A list of model names inside a text ("Claude or Codex", "Claude, Codex
# or Antigravity, the one you pick", "Claude and Codex are").
_NAMED = "|".join(re.escape(n) for n in MODEL_NAMES.values())
_LISTED = re.compile(rf"\b(?:{_NAMED})(?:(?:, | or | and )(?:{_NAMED}))+\b(?:, the one you pick)?(?P<are> are\b)?")


def for_set_up(text: str, up: list[str] | None = None) -> str:
    """`text` as this computer says it: with one hosted model set up, a
    list of model names is that model's name; with more, the text as it is."""
    up = set_up() if up is None else up
    if len(up) != 1:
        return text
    return _LISTED.sub(lambda m: MODEL_NAMES[up[0]] + (" is" if m["are"] else ""), text)


def _digests_what(task: str, what: str, verbose: bool) -> str:
    """The row's line: TECH when verbose. The digests line names admissions
    mail only while the admissions switch is on."""
    if task == "digests":
        try:
            on = _ea_config.admissions_filter_enabled()
        except Exception:
            on = False
        if not on:
            return DIGESTS_NO_ADMISSIONS[1 if verbose else 0]
    return TECH[task] if verbose else what


def keep_floor(pick: int = 0) -> str:
    """The keep floor's line, (plain, technical)[pick]. It names admissions
    mail only while the install's admissions switch is on
    (ea_config.admissions_filter_enabled), whatever the pack."""
    try:
        on = _ea_config.admissions_filter_enabled()
    except Exception:
        on = False
    return (KEEP_FLOOR if on else KEEP_FLOOR_NO_ADMISSIONS)[pick]
# Under the row, what Hosted means for a task with no Claude-or-Codex
# choice: (plain, technical).
HOSTED_NOTES = {
    "mail": ("On Claude or Codex: the model that does each task reads the whole message. It gets none "
             "of the mail that a rule of yours keeps private.",
             "Hosted turns the mail gate off: the lanes, on Claude or Codex, read the mail itself, "
             "less what a rule you stated keeps private."),
    "drafting": ("On Claude or Codex: the model that asks for the reply writes it.",
                 "Hosted turns the writer off: the turn's own model (Claude or Codex) writes the body."),
}
# The tasks whose hosted part is the model of the turn that asks (`mail`:
# the lane that reads the message; `drafting`: the turn that writes the
# reply), and how the screen names it.
TURN_TASKS = tuple(t for t in TASKS if sum(_ea_config.hosted_takes(m, t) for m in REGISTRY) < 2)
TURN_MODEL = "the model that runs the turn"
# Behind the "?" beside a task's name on the Settings screen: what the
# task is, in plain words, for the names that do not say it themselves.
HELP = {
    "mail": (f"When a new email comes in, {_brand.assistant()} reads it once and writes a short note: what the "
             "sender wants from you, by when, and who is involved. Your briefing, your to-do list "
             "and your replies work from these notes. On your own model, the full text of each email "
             "stays with your model. On Claude or Codex, the full email goes to that model."),
    "tagging": ("Puts colored labels (Outlook categories) on each new email: the project it belongs "
                "to, and what it wants from you, such as needs a reply, to do or just for your "
                "information. In Outlook you can search and filter by these labels. Sorting only "
                "adds labels. It never moves, answers or deletes an email."),
    "drafting": ("Writes the text of an email reply in your voice, from a short note on what the "
                 "reply must say. The reply waits as a draft, and nothing goes out until you tap "
                 "Send. On your own model, your model writes it. On Claude or Codex, the model that "
                 "asked for the reply writes it. Letters, such as recommendations, always come "
                 "from Claude or Codex."),
}
# Under a chat row set to Codex on a host with no mediator, what Codex
# cannot do there. With the mediator its network tools run outside the
# sandbox (mail_mediation's resident-net) and the row says nothing.
CODEX_NOTE = ("Codex cannot open web links, Drive, GitHub or Overleaf on this computer, "
              "because mail mediation is off. Setup turns it on.",
              "No mediator on this host: Codex runs with no network, so URL, Drive, GitHub, "
              "Overleaf and plugin turns work from prefetched pages and cached clones only; "
              "deploy/enable-mail-mediation.sh installs it.")
def _mediated() -> bool:
    """Does this host run the mediator?"""
    import mail_mediation
    return mail_mediation.mediation_active_for_resident()


# What a harness cannot do in chat, by harness (HOSTED_MODELS[...]["harness"]):
# the note, and whether the limit holds on this host. The chat row shows the
# note while chat runs on a model of that harness and the limit holds.
ANTIGRAVITY_NOTE = ("Antigravity handles chat and meeting scheduling. Choose a provider separately "
                    "for briefings, reviews and other background tasks.",
                    "Antigravity uses the resident’s agy CLI for chat and scheduling.")
HARNESS_LIMITS = {"codex": (CODEX_NOTE, lambda: not _mediated()),
                  "antigravity": (ANTIGRAVITY_NOTE, lambda: True)}


def harness_limit(harness: str, pick: int = 0) -> str:
    """What `harness` cannot do in chat on this host, (plain,
    technical)[pick]; '' for nothing."""
    note, holds = HARNESS_LIMITS.get(harness, (None, None))
    return note[pick] if note and holds() else ""


# The chat floor: the tasks that hold a conversation, which never run on
# the owner's own model while ea-config's `local_chat_ready` is false
# (chat_floor_holds). The note, (plain, technical), is what a refusal, a
# row, a refused `@local` tag and a refused `use local` pin say; the
# floor's name is what model_tiers.resolve carries as `floor`.
CHAT_FLOORED = ("chat", "scheduling")


def _or(items: list[str]) -> str:
    """Names a person picks one of: "Claude", "Claude or Codex", "Claude, Codex or Antigravity"."""
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} or {items[-1]}"


LOCAL_CHAT_NOTE = ("Your own model does not hold up in conversation yet. Chat and meeting scheduling use "
                   + _or([MODEL_NAMES[k] for k in REGISTRY if all(_ea_config.hosted_takes(k, t) for t in CHAT_FLOORED)])
                   + ", the one you pick.",
                   "Chat floor: chat and scheduling never run on the local model while "
                   "local_chat_ready is false in ea-config.json.")
LOCAL_CHAT_FLOOR = "local_chat"
# The built-in presets, defined here and never written: a label and a line
# in plain words, the task values, and the switch (`hosted_default`; absent
# leaves it as it is). A preset's `hosted` map is its overrides; absent, it
# has none. `private` keeps mail work where the remote switches put it,
# `auto`, and the conversations, the meeting times and the checks hosted.
_ALL_HOSTED = {**{t: "hosted" for t in TASKS}, "thread_state": "local"}
BUILTIN_PRESETS = {
    "private": {"label": "Private",
                "note": "Mail, replies, digests, your briefing and the weekly check go to your own "
                        "model where it is set up for them. Claude or Codex talks with you, finds "
                        "meeting times and checks the work.",
                "tasks": {"mail": "auto", "tagging": "auto", "drafting": "auto", "digests": "auto",
                          "briefing": "auto", "audit": "auto", "scheduling": "hosted",
                          "chat": "hosted", "thread_state": "local", "review": "hosted"}},
    "claude": {"label": "All Claude",
               "note": "Claude does every task. Your own model notices what needs you.",
               "tasks": dict(_ALL_HOSTED), "hosted_default": "claude"},
    "codex": {"label": "All Codex",
              "note": "Codex does every task. Your own model notices what needs you.",
              "tasks": dict(_ALL_HOSTED), "hosted_default": "codex"},
}
assert all(set(p["tasks"]) == set(TASKS) for p in BUILTIN_PRESETS.values())
# Where each chat lane's turns happen, as the web chat names them.
PLACES = {"main": f"Ask {_brand.assistant()}", "dm": "the cards to tap", "room": "project rooms"}
# The chat lanes (ea-chat-bot.py _turn_lane) and the task each belongs to.
LANE_TASK = {"main": "chat", "dm": "chat", "room": "chat",
             "sched-channel": "scheduling", "proactive": "scheduling"}


class RoutingRefused(ValueError):
    """A table that a floor, a value or the process refuses. The message
    says which in plain words (the Settings screen shows it); `tech` says
    it in the code's terms (the CLI prints it)."""

    def __init__(self, plain: str, tech: str = ""):
        super().__init__(plain)
        self.tech = tech or plain


class SetUpUnread(RoutingRefused):
    """The record of which hosted models are set up fails the owner checks
    or cannot be read. Nothing is guessed from it: the work stops with this
    message. A caller that falls back on other errors lets it through."""


class NotSetUp(RoutingRefused):
    """No hosted model that is set up can do this work."""


def _remote_cfg(cfg: dict | None) -> dict:
    if cfg is not None:
        return cfg
    import remote_llm
    return remote_llm.config()


# ── the hosted models ─────────────────────────────────────────────────

# The names that mean the owner's own model wherever the code records one:
# a tier, an arm, the release log's `local:<model>`, the tool gateway's
# `<model>+slim` and the pipeline's `pipeline/<model>`. Every other name,
# the empty one included, is a hosted (frontier) model: Claude, Codex or
# any model added later (is_hosted).
LOCAL_NAMES = ("local", "remote", "pipeline", "qwen", "on-prem", "onprem")


@dataclass(frozen=True)
class HostedModel:
    """One entry of ea_config.HOSTED_MODELS, by its key."""
    key: str
    name: str
    harness: str
    tier: str
    tiers: tuple
    arm: str
    names: tuple
    tasks: tuple | None

    @property
    def base(self) -> bool:
        """The bot's own model: every task can run on it, and a hosted
        model that gives no answer hands its call to it while it is set
        up (`fallback`)."""
        return self.key == BASE

    def takes(self, task: str) -> bool:
        return _ea_config.hosted_takes(self.key, task)


def _entry(key: str) -> HostedModel:
    m = REGISTRY[key]
    return HostedModel(key=key, name=m["name"], harness=m["harness"], tier=m["tier"],
                       tiers=tuple(m["tiers"]), arm=m["arm"], names=tuple(m["names"]),
                       tasks=None if m["tasks"] is None else tuple(m["tasks"]))


def hosted_models() -> list[HostedModel]:
    """Every hosted model, the base first."""
    return [_entry(k) for k in REGISTRY]


def base() -> HostedModel:
    return _entry(BASE)


def is_local(name: str) -> bool:
    """`name` is the local model: a tier or arm (`local`, `remote`,
    `pipeline`), `local:<model>`, the tool gateway's `<model>+slim` or
    `pipeline/<model>`."""
    n = str(name or "").strip().lower()
    return (n in LOCAL_NAMES or n.startswith(("local:", "pipeline/")) or n.endswith("+slim"))


def for_model(name: str) -> HostedModel | None:
    """The hosted model `name` belongs to: a HOSTED_MODELS key, a chat tier
    (`opus`, `fable`, `codex`), an arm, or a model id a run records
    (`claude-opus-5-5[1m]`, `sonnet`, `codex`, `gpt-...`). None for a
    local name and for a name no entry claims."""
    n = str(name or "").strip().lower()
    if not n or is_local(n):
        return None
    for key, m in REGISTRY.items():
        if n == key or n == m["arm"] or n in m["tiers"] or n.startswith(tuple(m["names"])):
            return _entry(key)
    return None


def family(name: str) -> str:
    """The HOSTED_MODELS key `name` belongs to; '' for none."""
    m = for_model(name)
    return m.key if m else ""


def is_hosted(name: str) -> bool:
    """True when `name` is a hosted model: any name that is not the local
    model's. The one class check the privacy paths make (keep levels, the
    keep floor, the release counts), so a switch between hosted models, or
    a new one, changes none of them. An unknown or empty name counts as
    hosted, so a privacy check fails closed; a routing branch that needs
    the model's registry entry asks `for_model`."""
    return not is_local(name)


def is_base(name: str) -> bool:
    """`name` is the base hosted model, the one the bot's own harness runs."""
    m = for_model(name)
    return bool(m and m.base)


def harness_of(name: str) -> str:
    """The harness that runs `name` (`claude`, `codex`); '' for a local or
    unknown name."""
    m = for_model(name)
    return m.harness if m else ""


def allowed(task: str) -> list[str]:
    """The hosted models `task` can take, the base first."""
    return [k for k in REGISTRY if _ea_config.hosted_takes(k, task)]


# ── which hosted models are set up ────────────────────────────────────
#
# "Set up" is a fact about the computer that lasts: the program is there
# and its login was made. A sign-in that expired, a plan at its limit or a
# probe that failed today is not that fact, so it never changes the answer.

# Where the resident finds each harness's program (its PATH, as
# codex_harness._bot_env gives it, without the venv) and the login file a
# harness keeps where the owner can look ('' for one it keeps out of the
# owner's sight: Claude's is in a 0700 folder, or in its settings on a
# Mac). A harness this map does not name counts as set up.
RESIDENT_PATH = ("ea-system/.venv/bin", ".local/bin", "/usr/local/bin", "/usr/bin", "/bin")
HARNESS_FILES = {"claude": ("claude", ""), "codex": ("codex", ".codex/auth.json"),
                 "antigravity": ("agy", "")}
# The setting that names a harness's program outside RESIDENT_PATH
# (ea-chat-bot.py _detect_claude_bin).
HARNESS_ENV = {"claude": "CLAUDE_BIN"}
# Setup's own record, owner-private: {"models": {"codex": true}}. True is
# set up, false is not; a model it does not name is looked for.
SET_UP_FILE = "models-set-up.json"


def _resident_home() -> Path | None:
    """The resident's home: EA_BOT_HOME, else its passwd entry; None when
    this host has no resident."""
    if os.environ.get("EA_BOT_HOME"):
        return Path(os.environ["EA_BOT_HOME"])
    try:
        import pwd
        return Path(pwd.getpwnam(os.environ.get("EA_RESIDENT_USER", "ea-bot")).pw_dir)
    except (ImportError, KeyError):
        return None


def _there(path: Path) -> bool | None:
    """True when `path` exists, False when it does not, None when this
    process may not look (a folder of the resident's it cannot open)."""
    try:
        os.stat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None


# The harnesses whose sandbox must be shown to have no network before a
# turn starts (sandbox_proof.py): ready only once the last probe passed.
# Codex states its closed network itself (CODEX_SANDBOX_NETWORK_DISABLED).
NETWORK_PROBED = frozenset({"antigravity"})
# The harnesses whose turn on a Mac starts the resident's own copy of the
# program and no other (codex_cli.resident_program).
MAC_OWN_COPY = frozenset({"codex"})
# The harnesses whose turn in a container starts only where the sandbox check
# passed at the container's start (codex_confined.container_refusal).
CONTAINER_CHECKED = frozenset({"codex"})


def _sandbox_shown_closed(harness: str) -> bool | None:
    """For a harness in NETWORK_PROBED, whether its last network probe
    passed; None when this process may not look. For one in
    CONTAINER_CHECKED, False in a container whose sandbox check did not
    pass, since no turn of it starts there. True for any other harness."""
    if harness in CONTAINER_CHECKED:
        import codex_confined
        return not codex_confined.container_refusal()
    if harness not in NETWORK_PROBED:
        return True
    try:
        import sandbox_proof
        return sandbox_proof.ready()
    except Exception:
        return None


def _program_and_login(home: Path | None) -> dict[str, tuple[bool, bool]]:
    """{model: (program, login)}: its harness's program is where the
    resident's turns find it, and the harness's login file is there (True
    for a harness that keeps none). A look this process may not take counts
    as found, so a model that works is never missed; with no resident on
    this host every model counts as found."""
    out = {}
    for key, m in REGISTRY.items():
        prog, login = HARNESS_FILES.get(m["harness"], ("", ""))
        if home is None or not prog:
            out[key] = (True, True)
            continue
        own = sys.platform == "darwin" and m["harness"] in MAC_OWN_COPY
        dirs = (".local/bin",) if own else RESIDENT_PATH
        look = [(Path(d) if d.startswith("/") else home / d) / prog for d in dirs]
        named = os.environ.get(HARNESS_ENV.get(m["harness"], ""), "")
        if os.path.isabs(named):
            look.append(Path(named))
        found = [_there(p) for p in look]
        has = True if True in found else (None if None in found else False)
        out[key] = (has is not False, not login or _there(home / login) is not False)
    return out


def _on_machine(home: Path | None) -> dict[str, bool]:
    """{model: found}: the program and its login file are both there."""
    return {key: prog and login for key, (prog, login) in _program_and_login(home).items()}


def _checked_marks(raw) -> dict[str, bool]:
    """The record's marks; ValueError for anything else in it."""
    marks = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(marks, dict):
        raise ValueError('it must hold {"models": {...}}')
    for k, v in marks.items():
        if k not in REGISTRY or not isinstance(v, bool):
            raise ValueError(f"models takes {', '.join(REGISTRY)}, each true or false")
    return dict(marks)


def set_up_marks() -> dict[str, bool]:
    """Setup's record, {} with none, whatever the folder it would be in is
    like. An owner process reads it from its private folder through the
    owner checks and raises SetUpUnread when a record is there and is not
    usable; the words name the folder where the folder is the reason. The
    resident cannot read that folder, so any other process works from what
    it finds."""
    ot = _ea_config._owner_trust()
    if not ot.is_owner_process():
        return {}
    path = ot.private_dir() / SET_UP_FILE
    try:
        os.lstat(path)
        return _checked_marks(json.loads(ot.read_owner_file(path)))
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, ot.OwnerTrustError, ValueError) as e:
        try:
            ot.check_owner_dir(path.parent)
        except (OSError, ot.OwnerTrustError):
            raise SetUpUnread(
                f"{_brand.product()} cannot trust its private folder ({path.parent}), because other accounts on "
                "this computer can change it, so it starts no work on a model. Run this as yourself: "
                f"chmod 700 {shlex.quote(str(path.parent))}",
                f"{path.parent} is not usable: {e}. It must be the owner's, mode 0700: "
                f"chmod 700 {shlex.quote(str(path.parent))}") from None
        raise SetUpUnread(
            f"{_brand.product()} cannot read its list of the models set up on this computer ({path}), so it "
            "starts no work on one. Remove that file and it looks for them itself.",
            f"{path} is not usable: {e}. It must be the owner's, mode 0600, one JSON object; "
            "remove it to have the computer itself answer") from None


def set_up(home: Path | None = None) -> list[str]:
    """The hosted models set up on this computer, the base first: the
    record's word for a model it names, what the computer shows for the
    rest. Where that is none, a model that only lost its sign-in is still
    the one in use here (`_signed_out`), so its own turn says what to do. A
    computer that shows not even that, with no record, says nothing either
    way: then every model counts, and the turn itself reports."""
    marks = set_up_marks()
    home = home if home is not None else _resident_home()
    found = _on_machine(home)
    out = [k for k in REGISTRY if marks.get(k, found[k])]
    if out:
        return out
    lost = _signed_out(home, marks)
    if lost:
        asked = _asked_for()
        out = [k for k in lost if k in asked or _own_copy(home, k)]
    return out if out or marks else list(REGISTRY)


def _signed_out(home: Path | None, marks: dict[str, bool]) -> list[str]:
    """The models whose program is there and whose login file is not,
    except one that the record says is not used."""
    return [k for k, (prog, login) in _program_and_login(home).items()
            if prog and not login and marks.get(k) is not False]


def _own_copy(home: Path | None, model: str) -> bool:
    """The resident has its own copy of the model's program, which only a
    setup step puts there. A program for the whole computer may be there
    for another person alone."""
    prog = HARNESS_FILES.get(REGISTRY[model]["harness"], ("", ""))[0]
    return bool(home and prog) and _there(home / ".local" / "bin" / prog) is True


def _asked_for() -> set[str]:
    """The models the owner's table names: the switch, an override, or a
    chat lane's own model (model_tiers)."""
    lanes = (_ea_config.get_tiers() or {}).get("lanes") or {}
    return {hosted_default(), *overrides().values(), *(family(v) for v in lanes.values())} - {""}


def watched(home: Path | None = None) -> list[str]:
    """The models whose sign-in a health check asks for: the ones set up
    here, and one that lost its sign-in while the owner's table still names
    it. That one runs nothing until it is signed in again, so `set_up`
    leaves it out where another model is set up, and only a check tells
    the owner."""
    up = set_up(home)
    lost = _signed_out(home if home is not None else _resident_home(), set_up_marks())
    asked = _asked_for() if lost else set()
    return [k for k in REGISTRY if k in up or (k in lost and k in asked)]


def is_watched(model: str) -> bool:
    return family(model) in watched()


def is_set_up(model: str) -> bool:
    """`model` (any name of a hosted model: for_model) is set up here."""
    m = for_model(model)
    return bool(m and m.key in set_up())


def _can_run(model: str, task: str) -> bool:
    """`model` can run `task`: a task of its entry, a task of the turn's
    own model, or no routing task at all ('')."""
    return not task or task in TURN_TASKS or _ea_config.hosted_takes(model, task)


def first_set_up(task: str = "") -> str:
    """The first model set up here that can run `task`, the base first;
    '' for none."""
    return next((k for k in set_up() if _can_run(k, task)), "")


def choose(task: str, want: str, up: list[str] | None = None) -> str:
    """The model `task` runs on when the owner's table asks for `want`:
    `want` where it can run the task and is set up, else the first set-up
    model that can. With none, the base, which is then not set up: a
    caller that starts work asks `need_set_up`."""
    can = [k for k in (set_up() if up is None else up) if _can_run(k, task)]
    if want in can and not (task in TURN_TASKS and BASE in can):
        return want
    return can[0] if can else BASE


def held(model: str, up: list[str] | None = None) -> bool:
    """`model` keeps the work an owner process gives it, though this
    computer does not show it: the base, with no word of the record on it.
    A pick of the owner's is moved off the base by the owner's own record
    alone; without one the work stops and says so (need_set_up)."""
    if not is_base(model) or family(model) in (set_up() if up is None else up):
        return False
    return _ea_config._owner_trust().is_owner_process() and family(model) not in set_up_marks()


def _pick(task: str, want: str, up: list[str], named: bool) -> str:
    """`choose`, except that a model the owner `named` keeps the task while
    it is `held`."""
    return want if named and held(want, up) else choose(task, want, up)


def fallback(model: str) -> str:
    """The model that takes a call `model` gave no answer to: the base,
    while it is set up. '' for the base itself and where the base is not
    set up: the work then ends and says why."""
    return BASE if not is_base(model) and is_set_up(BASE) else ""


def run_arm(arm: str) -> str:
    """The arm a chat turn runs on when `arm` is drawn: `arm` itself while
    its model is set up here (or it is no hosted model's), else the first
    set-up model's that can run a chat turn. Raises NotSetUp when none can."""
    m = for_model(arm)
    if m is None or is_set_up(m.key):
        return arm
    key = choose("chat", BASE)
    need_set_up(key)
    return REGISTRY[key]["arm"]


def not_set_up(model: str) -> str:
    """One plain line for a model that is not set up here."""
    up = set_up()
    return (f"{MODEL_NAMES.get(family(model), model)} is not set up on this computer."
            + (f" {_and([MODEL_NAMES[k] for k in up])} {'is' if len(up) == 1 else 'are'}." if up else ""))


def need_set_up(model: str, task: str | None = None) -> None:
    """Raise NotSetUp unless `model` is set up. With `task`, the words also
    say what to do when another model set up here can run it."""
    if not is_set_up(model):
        other = first_set_up(task) if task is not None else ""
        name = MODEL_NAMES.get(family(model), model)
        raise NotSetUp(not_set_up(model)
                       + (f" Settings picks {name} for this work. Pick {MODEL_NAMES[other]} there, "
                          f"or set {name} up again." if other else ""),
                       f"{family(model) or model} is not set up on this computer (set up: "
                       f"{', '.join(set_up()) or 'none'}); `model_routing.py set-up` lists them")


def says_not_set_up(main):
    """For a command that calls one model by name: `main`, which ends with
    the line on standard error and exit 3 where that model is not set up."""
    @functools.wraps(main)
    def run(*args, **kw):
        try:
            return main(*args, **kw)
        except (SetUpUnread, NotSetUp) as e:
            print(e, file=sys.stderr)
            return 3
    return run


def mark_set_up(model: str, on: bool | None) -> dict[str, bool]:
    """Record that `model` is set up (True) or is not (False), or drop its
    line so the computer answers for it (None). For setup and the scripts
    that install or remove a model, run as the owner. A record of the
    owner's that does not parse is written anew. Returns the marks."""
    if model not in REGISTRY:
        raise RoutingRefused(f"{_brand.product()} knows {_and(list(MODEL_NAMES.values()))}, not {model!r}.",
                             f"no hosted model {model!r}; the models are {', '.join(REGISTRY)}")
    ot = _ea_config._owner_trust()
    if not ot.is_owner_process():
        raise RoutingRefused(f"Only the part of {_brand.product()} that runs as you may change this.",
                             f"only the owner's processes write {SET_UP_FILE}")
    path, marks = ot.private_dir() / SET_UP_FILE, {}

    def change(old: str) -> str:
        try:
            marks.update(_checked_marks(json.loads(old)))
        except ValueError:
            pass
        marks.pop(model, None)
        if on is not None:
            marks[model] = bool(on)
        return json.dumps({"models": marks}, indent=2) + "\n"
    try:
        ot.update_owner_file(path, change)
    except (OSError, ot.OwnerTrustError) as e:
        raise RoutingRefused(f"{_brand.product()} could not write its list of the models set up on this computer.",
                             f"{path} was not written: {e}") from None
    return marks


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


# ── the table ─────────────────────────────────────────────────────────

def _block(routing: dict | None) -> dict:
    """The routing block as routing_from_block gives it; default
    ea_config.get_routing()."""
    return _ea_config.routing_from_block(routing if routing is not None else _ea_config.get_routing())


def table(routing: dict | None = None) -> dict[str, str]:
    """{task: value} with the floors applied. `routing` is a routing
    block ({"tasks": {...}, "hosted": {...}, "hosted_default": ...});
    default ea_config.get_routing()."""
    return dict(_block(routing)["tasks"])


def hosted_default(routing: dict | None = None) -> str:
    """The switch: the hosted model every task without an override runs
    on; '' when the owner has not set it (Claude, and the chat and
    scheduling lanes keep their tiers block)."""
    return _block(routing).get("hosted_default", "")


def overrides(routing: dict | None = None) -> dict[str, str]:
    """{task: model}: the tasks the owner set apart from the switch."""
    return dict(_block(routing)["hosted"])


def hosted_map(routing: dict | None = None) -> dict[str, str]:
    """{task: model} for every task: the task's override, else the switch
    (`hosted_default`), else the base (Claude), each among the models set
    up here that can run the task (`choose`). A pick of the owner's that
    is `held` keeps its task."""
    block = _block(routing)
    default, up = block.get("hosted_default") or BASE, set_up()
    return {task: _pick(task, block["hosted"].get(task) or default, up, _chosen(task, block)) for task in TASKS}


def default_model(routing: dict | None = None) -> str:
    """The model the switch gives: the owner's pick, set up or not, else
    the first one set up."""
    return hosted_default(routing) or first_set_up() or BASE


def hosted_source(task: str, routing: dict | None = None) -> str:
    """Where the task's hosted model comes from: `override` (its own
    entry), `default` (the switch, or the base with none set), or `fixed`
    (the task has no choice of its own, or the switch names a model that
    cannot take it, so it stays on the base)."""
    block = _block(routing)
    if task in TURN_TASKS:
        return "fixed"
    if task in block["hosted"]:
        return "override"
    default = block.get("hosted_default") or BASE
    return "default" if _ea_config.hosted_takes(default, task) else "fixed"


def _chosen(task: str, block: dict) -> bool:
    """The owner chose the task's hosted model: an override or the switch."""
    return task in block["hosted"] or bool(block.get("hosted_default"))


def asked_model(task: str, routing: dict | None = None) -> str:
    """The hosted model the owner's table asks for, set up here or not:
    the task's override, else the switch, else the base. For a line that
    says a pick is not set up; work runs on `hosted_model`."""
    block = _block(routing)
    asked = block["hosted"].get(task) or block.get("hosted_default") or BASE
    return asked if _ea_config.hosted_takes(asked, task) else BASE


# The lane whose tiers block named a hosted model for a task before the
# switch existed: with neither the switch nor an override set, it still does.
_TIERS_LANE = {"chat": "main", "scheduling": "sched-channel"}


def hosted_model(task: str, *, routing: dict | None = None, tiers: dict | None = None) -> str:
    """The hosted model (a HOSTED_MODELS key) `task` uses when it runs
    hosted: `hosted_map`. With no switch and no override set, the chat and
    scheduling tasks take the model the tiers block's lane default names
    (`codex` on the main or the scheduling channel's lane), as before the
    switch; every other task the base."""
    block = _block(routing)
    if _chosen(task, block) or task not in _TIERS_LANE:
        return hosted_map(block)[task]
    tiers = tiers if tiers is not None else _ea_config.get_tiers()
    named = family((tiers.get("lanes") or {}).get(_TIERS_LANE[task]))
    return choose(task, named or BASE)


def lane_hosted(lane: str, routing: dict | None = None) -> str:
    """The hosted model the owner chose for a chat lane's task (LANE_TASK):
    the override, else the switch; '' when neither is set, so the tiers
    block's lane default stands. model_tiers.resolve puts it over the
    tiers block."""
    task = LANE_TASK.get(lane)
    if not task:
        return ""
    block = _block(routing)
    return hosted_map(block)[task] if _chosen(task, block) else ""


def harness(agent: str, routing: dict | None = None) -> str:
    """The harness that runs the agent's Claude lane (`claude` or
    `codex`): its task's hosted model (AGENT_TASK, `hosted_map`), so the
    switch moves the briefings, the audit and the digests with the rest.
    An agent with no task runs on the base, or where the base is not set
    up on the first model that is, unless the switch names the base and it
    is `held`. Raises NotSetUp when none can run it.
    run-agent.sh asks before it starts the lane, and takes no other
    word."""
    task = AGENT_TASK.get(agent)
    model = hosted_map(routing)[task] if task else _pick("", BASE, set_up(), hosted_default(routing) == BASE)
    need_set_up(model, task or "")
    return REGISTRY[model]["harness"]


def value(task: str, routing: dict | None = None) -> str:
    return table(routing).get(task, "auto")


def local_ready(cfg: dict) -> bool:
    """The remote config names an endpoint and a model (remote_llm.config
    returns neither outside an owner process)."""
    return bool(cfg.get("endpoint") and cfg.get("model"))


def keeps_mail(cfg: dict) -> bool:
    """The keep levels of mail are in force: with a local model set up, and
    while the file that says so cannot be read, or names one that cannot be
    used beside a keep list (remote_llm.config, `keep_unread` and
    `keep_held`)."""
    return local_ready(cfg) or bool(cfg.get("keep_unread") or cfg.get("keep_held"))


def keep_listed(cfg: dict) -> bool:
    """The keep list keeps something: it names a domain or an address, its
    admissions rule is on (remote_llm.config() reads a missing value as
    on), or it cannot be read."""
    if cfg.get("keep_unread"):
        return True
    ks = cfg.get("keep_from_frontier")
    if not isinstance(ks, dict):
        ks = cfg.get("keep_from_anthropic") or {}
    return bool(ks.get("domains") or ks.get("addresses") or ks.get("admissions"))


def chat_floor_holds(task: str = "") -> bool:
    """The chat floor is in force (ea_config.local_chat_ready is false)
    and, with `task`, holds that task (CHAT_FLOORED). A config that cannot
    be read keeps the floor."""
    if task and task not in CHAT_FLOORED:
        return False
    try:
        return not _ea_config.local_chat_ready()
    except Exception:
        return True


def choice(task: str, *, cfg: dict | None = None, routing: dict | None = None) -> str:
    """What the table asks of the task once the endpoint, the chat floor
    and the keep floor apply: `local`, `hosted` or `auto` (the switches
    decide)."""
    v = value(task, routing)
    if v == "local" and chat_floor_holds(task):
        return "hosted"
    if v == "local":
        rc = _remote_cfg(cfg)
        if local_ready(rc):
            return "local"
        # No model to name, and a keep list nobody can read: the gate stays.
        return "auto" if task in KEEP_FLOORED and rc.get("keep_unread") else "hosted"
    if v == "hosted" and task in KEEP_FLOORED and keep_listed(_remote_cfg(cfg)):
        return "auto"
    return v


def local(task: str, *, switch_local: bool, cfg: dict | None = None,
          routing: dict | None = None) -> bool:
    """True when the local model does `task` now. `switch_local` is what
    the lane's own switch says, which `auto` keeps."""
    c = choice(task, cfg=cfg, routing=routing)
    return bool(switch_local) if c == "auto" else c == "local"


def mail_mode(raw: str, cfg: dict | None = None, routing: dict | None = None) -> str:
    """The mail part's mode after the table: `local` lifts off and shadow
    to enforce (sealed and ghost stay), with settings that cannot be read
    too; `hosted` turns the gate off."""
    c = choice("mail", cfg=cfg, routing=routing)
    if raw in ("off", "shadow") and (c == "local" or value("mail", routing) == "local" and c == "auto"):
        return "enforce"
    if c == "hosted":
        return "off"
    return raw


def scheduling_mode(raw: str, cfg: dict | None = None, routing: dict | None = None) -> str:
    """The scheduling agent's mode after the table: `hosted` stops it;
    `local` and `auto` keep the switch (enforce stays behind its gate).
    Under the chat floor `enforce` reads `shadow`: the agent runs beside
    the hosted turn and answers none."""
    if choice("scheduling", cfg=cfg, routing=routing) == "hosted":
        return "off"
    return "shadow" if raw == "enforce" and chat_floor_holds("scheduling") else raw


def lane_route(lane: str, routing: dict | None = None) -> str:
    """The table's value for a chat lane's task (LANE_TASK), `auto` for any
    other lane. model_tiers.resolve applies the endpoint and stakes rules."""
    task = LANE_TASK.get(lane)
    return value(task, routing) if task else "auto"


# ── the local model ───────────────────────────────────────────────────

def _signal(rec: dict) -> bool | None:
    """What one call record says about the endpoint: True it answered,
    False it failed, None neither (a full queue, an empty completion, a
    request the server refused as bad)."""
    if rec.get("ok"):
        return True
    err = str(rec.get("error") or "")
    if err.startswith(("no free request slot", "empty completion", "completion is not")) or \
            (err.startswith("HTTP 4") and not err.startswith(("HTTP 401", "HTTP 403", "HTTP 408", "HTTP 429"))):
        return None
    return False


def _last_call(path: Path, tail_bytes: int = 65536) -> dict | None:
    """The newest call record in calls.jsonl that says something about the
    endpoint, from the file's last `tail_bytes`."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - tail_bytes))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and not str(rec.get("purpose") or "").startswith("mail-tune") \
                and _signal(rec) is not None:
            return rec
    return None


def _ago(ts: str) -> str:
    try:
        secs = time.time() - datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return "some time"
    if secs < 90:
        return "1 min"
    if secs < 5400:
        return f"{secs / 60:.0f} min"
    if secs < 172800:
        return f"{secs / 3600:.0f} h"
    return f"{secs / 86400:.0f} days"


def _minutes(seconds: float) -> int:
    return max(1, int(seconds // 60))


def local_status(cfg: dict | None = None, *, verbose: bool = False) -> dict:
    """{"configured", "model", "reachable", "detail"}: the endpoint's state
    from what the lanes already record (the reload state, the request
    breaker and the last call in calls.jsonl), with no call of its own.
    `reachable` is None when nothing says either way. While the server
    loads the model (remote_llm, "A reload") it is None with `loading`
    true and `until`; loading answers past remote_llm.DOWN_AFTER_S are
    False with `down_since`, the episode's start. `detail` is plain words,
    or with `verbose` the technical cause (the file, the secret, the
    server's answers, the last error). `remote_llm.py ping` makes a live
    call."""
    cfg = _remote_cfg(cfg)

    def say(plain: str, tech: str) -> str:
        return tech if verbose else plain
    if not local_ready(cfg):
        return {"configured": False, "model": "", "reachable": None,
                "detail": say("Your own model is not set up.",
                              "No local model is set up (remote-llm.json names no endpoint).")}
    import remote_llm
    out = {"configured": True, "model": cfg["model"], "reachable": None, "detail": ""}
    if not remote_llm.api_key():
        out.update(reachable=False, detail=say(
            "Its access key is missing.", f"{remote_llm.SECRET_NAME} is not in the private secrets.env."))
        return out
    now = remote_llm._clock()
    load = remote_llm.reload_status(now)
    words = remote_llm.FORM_WORDS.get(load.get("form") or "", "")
    if load["state"] == "loading":
        m = load["minutes"]
        out.update(loading=True, until=load["until"], detail=say(
            f"It is loading on its server and answers again in about {m} min.",
            f"The server is loading the model: {words or 'loading'}; it began "
            f"{_minutes(now - load['since'])} min ago, about {m} min left."))
        return out
    breaker = remote_llm._breaker("")
    paused = breaker is not None and breaker.is_open()
    if load["state"] == "down":
        n = _minutes(now - load["since"])
        out.update(reachable=False, down_since=load["since"], detail=say(
            f"It has not answered for {n} min."
            + (f" {_brand.assistant()} tries it again in 15 minutes." if paused else ""),
            f"Down for {n} min: {words or 'no answer'}, past a load's worth of time "
            f"({remote_llm.DOWN_AFTER_S // 60} min)." + (" Calls pause for 15 minutes." if paused else "")))
        return out
    rec = _last_call(remote_llm.store_dir() / "calls.jsonl")
    form_words = remote_llm.FORM_WORDS.get(str((rec or {}).get("form") or ""), "")
    if paused:
        out.update(reachable=False, detail=say(
            f"It failed several times in a row; {_brand.assistant()} tries it again in 15 minutes.",
            "It failed several times in a row; calls pause for 15 minutes."
            + (f" The last failure: {form_words}." if form_words and rec and not rec.get("ok") else "")))
        return out
    if rec is None:
        out["detail"] = say(f"{_brand.assistant()} has not used it yet.", "No call yet.")
    elif rec.get("ok"):
        out.update(reachable=True, detail=f"Answered {_ago(rec.get('ts'))} ago.")
    elif rec.get("class") == "loading":
        # A load no one asked about since: nothing says it is down.
        out["detail"] = say(f"It was loading when last asked, {_ago(rec.get('ts'))} ago.",
                            f"The last call, {_ago(rec.get('ts'))} ago, found it loading: {form_words}.")
    else:
        ago = _ago(rec.get("ts"))
        out.update(reachable=False, detail=say(
            f"It did not answer when last asked, {ago} ago.",
            f"The last call failed {ago} ago" + (f" ({form_words})" if form_words else "")
            + f": {str(rec.get('error') or '')[:120]}"))
    return out


# ── what each task runs on now ────────────────────────────────────────

# What `auto` did, in plain words, by where it put the task. `{hosted}`
# is the hosted model's name.
AUTO_SAYS = {"local": "Auto picked your own model", "hosted": "Auto picked {hosted}",
             "mixed": "Auto is trying your own model and {hosted} side by side"}
JUDGMENT = "these are judgment calls, so your own model never makes them"
NOT_SET_UP = "your own model is not set up, so {hosted} does it"


def _switch_state(task: str, cfg: dict, tiers: dict, done: dict, name: str) -> tuple[str, str, str]:
    """(local | hosted | mixed, plain why, technical why): where the remote
    layer's switches and the tiers block put the task, which `auto` keeps.
    `done` holds the rows made so far ({task: effective}); tagging follows
    the mail row. `name` is the task's hosted model, as the screen says it."""
    import remote_llm

    def onoff(flag: bool) -> str:
        return "local" if flag else "hosted"

    def says(eff: str) -> str:
        return AUTO_SAYS[eff].format(hosted=name)
    if task == "mail":
        m = remote_llm.switch_mode("mail", cfg)
        eff = onoff(m in ("enforce", "ghost", "sealed"))
        return eff, says(eff), f"the mail switch is {m}"
    if task == "tagging":
        on = done.get("mail") == "local"
        return (onoff(on), f'Auto does what "{TASKS["mail"][0]}" does',
                "it follows the mail gate, which is " + ("on" if on else "off"))
    if task in ("drafting", "digests", "briefing", "audit"):
        key = {"briefing": "briefings", "audit": "audits"}.get(task, task)
        val = cfg.get(key) or "off"
        eff = "mixed" if val == "ab" else onoff(val == "remote")
        return eff, says(eff), f"the {key} switch is {val}"
    if task == "thread_state":
        if local_ready(cfg):
            return ("local", f"Auto uses your own model, and {name} takes what it leaves",
                    "it runs on the local model; the hosted model takes the threads left "
                    "when it does not answer")
        return ("hosted", NOT_SET_UP.format(hosted=name),
                "no local model is set up; the hosted model judges, one call a tick")
    lanes = tiers.get("lanes") or {}
    if task == "scheduling":
        m = remote_llm.switch_mode("scheduling", cfg)
        lane = lanes.get("sched-channel") == "local"
        eff = onoff(m == "enforce" or lane)
        return eff, says(eff), (f"the scheduling switch is {m}"
                                + ("; the channel's tier is local" if lane else ""))
    if task == "chat":
        on = [k for k in ("main", "dm", "room") if lanes.get(k) == "local"]
        if not on:
            return ("hosted", f"Auto picked {name}; start a message with @local to have your own "
                              "model answer it",
                    "no chat lane's tier is local; @local or `use local` picks it per topic")
        if len(on) == 3:
            return "local", says("local"), f"the tier is local in {', '.join(on)}"
        return ("mixed", f"Auto picked your own model for {_and([PLACES[k] for k in on])}, "
                         f"and {name} for the rest", f"the tier is local in {', '.join(on)}")
    return "hosted", JUDGMENT, "the stakes floor"


def hosted_name(task: str, model: str) -> str:
    """The task's hosted part as the screen names it: the model's name, or
    TURN_MODEL for a task the model of the turn does."""
    return TURN_MODEL if task in TURN_TASKS else MODEL_NAMES.get(model, model)


def runs_on(effective: str, hosted: str, task: str = "") -> str:
    """What the task runs on now, as the screen says it."""
    name = hosted_name(task, hosted)
    return {"local": "your own model", "hosted": name,
            "mixed": f"your own model and {name}"}.get(effective, effective)


def _fixed_why(task: str, asked: str, model: str, pick: int) -> str:
    """Why a `fixed` task has no pick of its own, or runs on another model
    than the switch names, (plain, technical)[pick]."""
    if task in TURN_TASKS:
        return ("it has no hosted model of its own to pick",
                "no hosted model of its own: " + HOSTED_NOTES.get(task, ("", "it takes only the base"))[1]
                )[pick]
    name = MODEL_NAMES.get(asked, asked)
    return (f"{name} cannot do it, so it stays on {MODEL_NAMES[model]}",
            f"{asked} cannot take {task}; it reads {model}")[pick]


def rows(*, cfg: dict | None = None, routing: dict | None = None,
         tiers: dict | None = None, verbose: bool = False) -> list[dict]:
    """One row per task for the screen, the doctor and the chat command:
    {"task", "label", "what", "value", "allowed", "locked", "floor",
    "effective" (local | hosted | mixed), "why", "hosted" (claude |
    codex: the model its hosted part uses), "hosted_name" (that model as
    the screen names it), "hosted_allowed" (the hosted models set up here
    that it can take), "hosted_source" (default | override | fixed:
    hosted_source), "hosted_why" (why a fixed task stays where it is, ''
    otherwise), "hosted_note", "runs_on" (what it runs on now, named),
    "help" (the "?" text, '' for none)}. `what`, `floor`, `hosted_note`,
    `hosted_why` and `why` are plain words, or with `verbose` the code's
    terms; `help` is plain words always."""
    cfg = _remote_cfg(cfg)
    tiers = tiers if tiers is not None else _ea_config.get_tiers()
    block = _block(routing)
    tab = table(block)
    kept = keep_listed(cfg)
    pick = 1 if verbose else 0
    asked, up = default_model(block), set_up()
    kept_line = for_set_up(keep_floor(pick), up) if kept else ""
    out, done = [], {}
    for task, (label, what) in TASKS.items():
        what = _digests_what(task, what, verbose)
        v = tab[task]
        hm = hosted_model(task, routing=block, tiers=tiers)
        name = hosted_name(task, hm) if not verbose else f"the hosted model ({hm})"
        source = hosted_source(task, block)
        row = {"task": task, "label": label, "what": what, "value": v,
               "allowed": list(VALUES), "locked": False, "floor": "", "hosted": hm,
               "hosted_name": hosted_name(task, hm),
               "hosted_allowed": [m for m in allowed(task) if m in up], "hosted_source": source,
               "hosted_why": _fixed_why(task, asked, hm, pick) if source == "fixed" else "",
               "hosted_note": for_set_up(HOSTED_NOTES[task][pick], up) if task in HOSTED_NOTES else "",
               "help": for_set_up(HELP.get(task, ""), up)}
        if task == "chat":
            row["hosted_note"] = harness_limit(REGISTRY[hm]["harness"], pick) or row["hosted_note"]
        if task in FLOORS:
            row.update(allowed=[FLOORS[task]], locked=True, floor=for_set_up(STAKES_FLOOR[pick], up))
        elif task in KEEP_FLOORED and kept:
            row.update(allowed=["local", "auto"], floor=kept_line)
        floored = chat_floor_holds(task)
        row["not_yet"] = floored
        if floored:
            row.update(allowed=[a for a in row["allowed"] if a != "local"], floor=for_set_up(LOCAL_CHAT_NOTE[pick], up))
        c = choice(task, cfg=cfg, routing={"tasks": tab})
        judged = "the hosted model judges, one call a tick" if task == "thread_state" else ""
        if task in FLOORS:
            eff, why = FLOORS[task], (JUDGMENT, "the stakes floor")
        elif c == "local":
            eff, why = "local", ("set to your own model", "set to local")
        elif floored and v != "hosted":
            eff, why = "hosted", (f"{name} does it: your own model is not ready for conversation yet",
                                  f"set to {v}, on {hm}: the chat floor holds")
        elif c == "hosted" and v == "local":
            eff, why = "hosted", (f"set to your own model, but {NOT_SET_UP.format(hosted=name)}",
                                  "set to local, but no local model is set up"
                                  + (f"; {judged}" if judged else ""))
        elif c == "hosted":
            eff, why = "hosted", (f"set to {name}",
                                  f"set to hosted, on {hm}" + (f": {judged}" if judged else ""))
        else:
            eff, plain, tech = _switch_state(task, cfg, tiers, done, name)
            why = (plain, tech)
            if v == "hosted":
                why = (f"{name[:1].upper()}{name[1:]} waits while you keep some mail away from hosted models; {plain}",
                       f"hosted waits on the keep floor; {tech}")
        row.update(effective=eff, why=why[pick], runs_on=runs_on(eff, hm, task))
        done[task] = eff
        out.append(row)
    return out


# ── the simple view ───────────────────────────────────────────────────
#
# The Models page opens on one choice: which hosted model does the work,
# which is the switch (`hosted_default`) and nothing else. A pick there
# saves the switch alone, so it never touches a task's value (a task on
# the owner's own model stays there) or a task's override. Everything
# else on the page sits under Advanced.

def hosted_ready(home: Path | None = None) -> dict[str, bool]:
    """{model: ready} for the page's one choice: set up on this computer
    (the record, else what the computer shows) and, for a model whose
    sandbox is probed, and for Codex in a container, the last probe passed,
    since its turns start on nothing else. Unlike `set_up` it says False for every model on a
    computer that shows none."""
    marks = set_up_marks()
    found = _on_machine(home if home is not None else _resident_home())
    return {k: marks.get(k, found[k]) and _sandbox_shown_closed(m["harness"]) is not False
            for k, m in REGISTRY.items()}


def _some(clauses: list[str]) -> str:
    """'Some tasks a.', 'Some tasks a or b.', 'Some tasks a, b or c.'"""
    if len(clauses) == 1:
        return f"Some tasks {clauses[0]}."
    return f"Some tasks {', '.join(clauses[:-1])} or {clauses[-1]}."


# While the owner's pick is `held`: only the chat turns move to another model.
HELD = "Only chat runs on {other}. For the rest, pick {other} or set {pick} up again."


def _waits(data_rows: list[dict], pick: str) -> bool:
    """`pick` is not set up here and still holds its tasks (`held`)."""
    return is_base(pick) and any(r["hosted"] == pick for r in data_rows)


def simple_view(data_rows: list[dict], block: dict, ready: dict[str, bool]) -> dict:
    """The page's one choice, in plain words: {"model" (the switch, the
    base when unset), "choices" [{"model", "name", "ready"}], "line" (with
    exactly one model set up: which one does the work; with a pick that
    waits: what to do; '' otherwise),
    "custom" (true when a pick here leaves some task where it is, or the
    tasks do not all run on the model shown), "custom_line"}. Custom is a
    task on the owner's own model now, a task with an override, or, with
    no switch set, a task whose tiers block names another model. While
    the pick is not set up, the tasks that follow it are not custom: they
    run on the model that is, or wait for the pick while it is `held`."""
    pick = default_model(block)
    choices = [{"model": k, "name": MODEL_NAMES[k], "ready": bool(ready.get(k, True))} for k in REGISTRY]
    up = [c for c in choices if c["ready"]]
    line = ""
    if len(up) == 1:
        only = up[0]
        line = (f"{only['name']} does the work. "
                f"{_and([c['name'] for c in choices if not c['ready']])} "
                f"{'is' if len(choices) == 2 else 'are'} not set up on this computer."
                if only["model"] == pick else
                f"{MODEL_NAMES[pick]} is picked, but it is not set up on this computer. "
                + (HELD.format(pick=MODEL_NAMES[pick], other=only["name"]) if _waits(data_rows, pick) else
                   f"{only['name']} does the work until it is."))
    elif up and pick not in [c["model"] for c in up] and _waits(data_rows, pick):
        line = (f"{MODEL_NAMES[pick]} is picked, but it is not set up on this computer. "
                + HELD.format(pick=MODEL_NAMES[pick], other=up[0]["name"]))
    clauses = []
    if any(r["effective"] in ("local", "mixed") for r in data_rows):
        clauses.append("run on your own model")
    if block["hosted"]:
        clauses.append("have their own pick")
    others = sorted({r["hosted"] for r in data_rows
                     if r["hosted_source"] != "fixed" and r["hosted"] != pick and r["task"] not in block["hosted"]})
    if others and (not up or pick in [c["model"] for c in up]):
        clauses.append("run on " + _and([MODEL_NAMES[m] for m in others]))
    return {"model": pick, "choices": choices, "line": line, "custom": bool(clauses),
            "custom_line": (f"Custom settings are on. {_some(clauses)} "
                            "A pick here changes only the tasks that follow it.") if clauses else ""}


def payload(*, cfg: dict | None = None, routing: dict | None = None,
            tiers: dict | None = None, verbose: bool = False, ready: dict | None = None) -> dict:
    """The Settings screen's data (GET /api/settings/routing), in plain
    words; `verbose` gives the code's terms (`show --verbose`, the doctor).
    `simple` is the page's one choice (simple_view); `ready` says which
    hosted models are ready, default hosted_ready(). `hosted_values` holds
    the models to choose from: the ones set up here, and the one picked;
    `hosted_names` names those and each row's."""
    cfg = _remote_cfg(cfg)
    source = "given" if routing is not None else _ea_config.get_routing_source()[1]
    default = hosted_default(routing)
    tiers = tiers if tiers is not None else _ea_config.get_tiers()
    table_rows = rows(cfg=cfg, routing=routing, tiers=tiers, verbose=verbose)
    up, now = set_up(), default_model(routing)
    values = [m for m in HOSTED if m in up or m == now]
    named = {*values, *(r["hosted"] for r in table_rows)}
    return {"local": local_status(cfg, verbose=verbose), "source": source, "values": list(VALUES),
            "hosted_values": values, "hosted_names": {k: v for k, v in MODEL_NAMES.items() if k in named},
            "hosted_default": now, "hosted_default_set": bool(default), "set_up": up,
            "presets": preset_list(routing), "preset_now": preset_now(routing),
            "simple": simple_view(table_rows, _block(routing), hosted_ready() if ready is None else ready),
            "rows": table_rows}


def _set_up_line(data: dict) -> str:
    """After the switch: the one model set up here, or a pick that is not
    set up; '' while the pick is one of several that are."""
    up, pick = data.get("set_up"), data["hosted_default"]
    if up is None or (len(up) > 1 and pick in up):
        return ""
    if not up:
        return " No hosted model is set up on this computer."
    if pick not in up:
        if _waits(data["rows"], pick):
            return (f" {MODEL_NAMES[pick]} is not set up on this computer. "
                    + HELD.format(pick=MODEL_NAMES[pick], other=MODEL_NAMES[up[0]]))
        return (f" {MODEL_NAMES[pick]} is not set up on this computer, "
                f"so {MODEL_NAMES[up[0]]} does the work until it is.")
    return f" Only {MODEL_NAMES[up[0]]} is set up on this computer."


def lines(data: dict | None = None) -> list[str]:
    """The table as chat lines (the `routing` command, `show`): the hosted
    model first, then each task with its hosted model marked `default`
    (it follows the switch), `override` (its own choice) or `fixed` (with
    why); a task of the turn's own model says so instead."""
    data = data if data is not None else payload()
    loc = data["local"]
    head = (f"Local model {loc['model']}: {loc['detail']}" if loc["configured"] else loc["detail"])
    out = [f":control_knobs: *Model routing.* {head}"]
    default = MODEL_NAMES.get(data["hosted_default"], data["hosted_default"])
    out.append(f"*Hosted model:* {default} for every task not set apart"
               + ("." if data.get("hosted_default_set") else " (not chosen yet).")
               + _set_up_line(data))
    for r in data["rows"]:
        mark = r.get("hosted_source", "default")
        if mark == "fixed":
            mark = f"fixed: {r['hosted_why']}"
        name = r.get("hosted_name") or MODEL_NAMES.get(r["hosted"], r["hosted"])
        on = name if r["task"] in TURN_TASKS else f"{name} ({mark})"
        out.append(f"- *{r['label']}* (`{r['task']}`): {r['value']}, hosted on "
                   f"{on}, now {r['runs_on']} ({r['why']})"
                   + ("; your own model: not yet" if r.get("not_yet") else ""))
    if any(r.get("not_yet") for r in data["rows"]):
        out.append(for_set_up(LOCAL_CHAT_NOTE[0], data.get("set_up") or []))
    if data.get("presets"):
        out.append("Presets: " + ", ".join(f"{p['label']} (`{p['name']}`)" for p in data["presets"])
                   + (f"; now {data['preset_now']}"
                      if data.get("preset_now") in {p["name"] for p in data["presets"]} else "") + ".")
    if str(data.get("source", "")).startswith("refused"):
        out.append(f"routing.json is {data['source']}; every task reads auto.")
    out.append("Change it in the web chat's Settings, or as the owner: "
               "`python3 preprocessor/model_routing.py set-hosted <provider> [--task <task>]`, "
               "`set-hosted --clear-task <task>`, `set <task> local|hosted|auto`, or "
               "`preset apply <name>`.")
    return out


# ── saving ────────────────────────────────────────────────────────────

def _refusals(tasks: dict, kept: bool, hosted: dict | None = None,
              default=None) -> list[tuple[str, str]]:
    """(plain, technical) for each task `save` refuses: an unknown task, a
    value that is not local, hosted or auto, a value under the stakes
    floor, and `hosted` under the keep floor while the keep list keeps
    anything; in `hosted`, a model that is not a hosted model (FOLLOW
    drops an override), a model for a task it cannot take, and a model not
    set up here; for the switch (`default`), a model that is not a hosted
    model, or is not set up here. The technical
    text is ea_config.routing_problems' own."""
    out = []
    up = set_up()
    names = " or ".join(MODEL_NAMES[k] for k in REGISTRY if k in up or not up)
    if default is not None and default not in HOSTED:
        out.append((f"The hosted model is {names}.",
                    "; ".join(_ea_config.routing_problems({"hosted_default": default}))))
    elif default is not None and not is_set_up(default):
        out.append((not_set_up(default), f"hosted_default: {default} is not set up on this computer"))
    for task, m in (hosted or {}).items():
        tech = _ea_config.routing_problems({"hosted": {task: m}})
        name = f'"{TASKS[task][0]}"' if task in TASKS else ""
        if task not in TASKS:
            plain = f"{_brand.product()} has no task named {task!r}."
        elif m == FOLLOW:
            continue
        elif m not in HOSTED:
            plain = f"{name} takes {names} as its hosted model."
        elif tech:
            plain = f"{name} has no hosted model of its own to pick. " + (
                for_set_up(HOSTED_NOTES[task][0], up) if task in HOSTED_NOTES else f"{MODEL_NAMES[m]} cannot do it yet.")
        elif not is_set_up(m):
            plain, tech = not_set_up(m), [f"hosted {task}: {m} is not set up on this computer"]
        else:
            continue
        out.append((plain, "; ".join(tech)))
    for task, v in tasks.items():
        tech = _ea_config.routing_problems({"tasks": {task: v}})
        name = f'"{TASKS[task][0]}"' if task in TASKS else ""
        if task not in TASKS:
            plain = f"{_brand.product()} has no task named {task!r}."
        elif v not in VALUES:
            can = [k for k in allowed(task) if k in up] or allowed(task)
            plain = f"{name} takes your own model, {_or([MODEL_NAMES[k] for k in can])}, or Auto."
        elif tech:
            plain = for_set_up(f"{name} always stays on Claude or Codex: {JUDGMENT}.", up)
        elif v == "local" and chat_floor_holds(task):
            plain, tech = for_set_up(LOCAL_CHAT_NOTE[0], up), [f"{task}: {LOCAL_CHAT_NOTE[1]}"]
        elif v == "hosted" and task in KEEP_FLOORED and kept:
            plain = for_set_up(f"{name} cannot use Claude or Codex while you keep some mail away "
                               "from hosted models.", up)
            tech = [f"{task} cannot be hosted while the keep list has entries (the keep floor)"]
        else:
            continue
        out.append((plain, "; ".join(tech)))
    return out


def save(tasks, *, hosted=None, hosted_default=None, cfg: dict | None = None, via: str = "cli",
         who: dict | None = None, replace_hosted: bool = False, presets: dict | None = None,
         preset: str = "") -> dict:
    """Merge `tasks` ({task: value}), `hosted` ({task: claude | codex},
    or FOLLOW to drop the task's override) and the switch `hosted_default`
    (claude | codex) over the table in force and write
    <private_dir>/routing.json (0600). Owner processes only. Overrides
    stay when the switch moves. Raises RoutingRefused for an unknown task
    or value, a floored value, `hosted` on a keep-floored task while the
    keep list keeps anything, a model for a task it cannot take, or a
    model that is not set up on this computer. `who`
    ({"credential", "device"}, from the web front end) goes into the
    change log line. `replace_hosted` makes `hosted` the whole override
    map (a preset); `presets` ({name: snapshot}) is merged into the saved
    presets; `preset` names the preset applied, for the log."""
    tasks = {} if tasks is None else tasks
    hosted = {} if hosted is None else hosted
    if not isinstance(tasks, dict) or not isinstance(hosted, dict) or \
            not (tasks or hosted or hosted_default or presets or replace_hosted):
        raise RoutingRefused(for_set_up("Choose your own model, Claude or Codex, or Auto for at least one task."),
                             "tasks and hosted must be JSON objects that name at least one task, "
                             "or hosted_default a hosted model")
    problems = _refusals(tasks, keep_listed(_remote_cfg(cfg)), hosted, hosted_default)
    if problems:
        raise RoutingRefused(" ".join(dict.fromkeys(p for p, _t in problems)),
                             "; ".join(t for _p, t in problems))
    ot = _ea_config._owner_trust()
    if not ot.is_owner_process():
        raise RoutingRefused(f"{_brand.product()} could not save: only the part of {_brand.product()} that runs as you "
                             "may change these settings.",
                             "only the owner's processes write the routing table")
    current, _source = _ea_config.get_routing_source()
    picked = {k: v for k, v in {**({} if replace_hosted else current.get("hosted", {})), **hosted}.items()
              if hosted.get(k) != FOLLOW}
    raw = {"tasks": {**current["tasks"], **tasks}, "hosted": picked}
    if hosted_default or current.get("hosted_default"):
        raw["hosted_default"] = hosted_default or current["hosted_default"]
    if current.get("presets") or presets:
        raw["presets"] = {**current.get("presets", {}), **(presets or {})}
    block = _ea_config.routing_from_block(raw)
    try:
        ot.write_owner_file(ot.private_dir() / ot.ROUTING_FILE,
                            (json.dumps(block, indent=2) + "\n").encode(), mode=0o600)
    except (OSError, ot.OwnerTrustError) as e:
        raise RoutingRefused(f"{_brand.product()} could not write the settings file.",
                             f"routing.json was not written: {e}") from None
    try:
        import remote_llm
        changed = {k: [current["tasks"][k], v] for k, v in block["tasks"].items()
                   if current["tasks"][k] != v}
        was = current.get("hosted", {})
        changed.update({f"hosted.{k}": [was.get(k, ""), block["hosted"].get(k, "")]
                        for k in {**was, **block["hosted"]}
                        if was.get(k, "") != block["hosted"].get(k, "")})
        if current.get("hosted_default", "") != block.get("hosted_default", ""):
            changed["hosted_default"] = [current.get("hosted_default", ""), block["hosted_default"]]
        changed.update({f"presets.{k}": ["", "saved"] for k in (presets or {})})
        line = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                "via": via, "changed": changed}
        if preset:
            line["preset"] = preset
        for key in ("credential", "device"):
            if (who or {}).get(key):
                line[key] = str(who[key])[:80]
        remote_llm.append(CHANGES, line)
    except Exception:
        pass
    return block


# ── presets ───────────────────────────────────────────────────────────

def presets(routing: dict | None = None) -> dict[str, dict]:
    """Every preset by name: the built-ins, then the owner's saved ones."""
    return {**BUILTIN_PRESETS, **_block(routing).get("presets", {})}


def preset_list(routing: dict | None = None) -> list[dict]:
    """[{"name", "label", "note", "builtin"}] for the screen and `preset
    list`, in plain words, without a preset that names a model not set up
    here (applying it is refused)."""
    up = set_up()
    known = {*up, None, ""}

    def note(k: str, p: dict) -> str:
        text = str(p.get("note") or "")
        return for_set_up(text, up) if k in BUILTIN_PRESETS else text
    return [{"name": k, "label": p.get("label") or k, "note": note(k, p),
             "builtin": k in BUILTIN_PRESETS} for k, p in presets(routing).items()
            if {p.get("hosted_default"), *(p.get("hosted") or {}).values()} <= known]


def _preset_effect(p: dict, block: dict) -> tuple:
    """What applying `p` over `block` leaves: (tasks, switch, overrides)."""
    tasks = {**block["tasks"], **p.get("tasks", {}), **FLOORS}
    return tasks, p.get("hosted_default") or block.get("hosted_default", ""), dict(p.get("hosted") or {})


def preset_now(routing: dict | None = None) -> str:
    """The name of the preset the table in force matches, '' for none; a
    saved preset before a built-in that makes the same table."""
    block = _block(routing)
    now = (block["tasks"], block.get("hosted_default", ""), block["hosted"])
    ordered = {**block.get("presets", {}), **BUILTIN_PRESETS}
    return next((k for k, p in ordered.items() if _preset_effect(p, block) == now), "")


def apply_preset(name: str, *, cfg: dict | None = None, via: str = "cli",
                 who: dict | None = None) -> dict:
    """Write the preset's task values and switch, and make its overrides
    the whole override map. Under the keep floor a `hosted` value on a
    keep-floored task is written as `auto`, and `notes` says so; a value
    a floor refuses (the chat floor, the stakes floor) refuses the whole
    preset. Returns {"block", "notes"}."""
    p = presets().get(str(name or ""))
    if p is None:
        raise RoutingRefused(f"{_brand.product()} has no preset named {name!r}.", f"no preset {name!r}")
    tasks = dict(p.get("tasks") or {})
    notes = []
    held = [t for t in KEEP_FLOORED if tasks.get(t) == "hosted"] if keep_listed(_remote_cfg(cfg)) else []
    if held:
        tasks.update({t: "auto" for t in held})
        notes.append(f"{_and([TASKS[t][0] for t in held])} stay on Auto while you keep some mail "
                     "away from hosted models.")
    block = save(tasks, hosted=dict(p.get("hosted") or {}), hosted_default=p.get("hosted_default") or None,
                 replace_hosted=True, cfg=cfg, via=via, who=who, preset=name)
    return {"block": block, "notes": notes}


def save_preset(name: str, note: str = "", *, via: str = "cli", who: dict | None = None) -> dict:
    """Keep the table in force (task values, switch, overrides) under
    `name` in routing.json's `presets`; a name a built-in has is refused."""
    name = str(name or "").strip()
    if name.lower() in BUILTIN_PRESETS:
        raise RoutingRefused(f"That name belongs to a preset {_brand.product()} has. Pick another name.",
                             f"{name!r} is a built-in preset")
    current, _source = _ea_config.get_routing_source()
    snap = {"label": name, "tasks": dict(current["tasks"]), "hosted": dict(current["hosted"]),
            "note": str(note or "")[:200],
            "saved": datetime.now().astimezone().isoformat(timespec="seconds")}
    if current.get("hosted_default"):
        snap["hosted_default"] = current["hosted_default"]
    why = _ea_config.preset_problems(name, snap)
    if why:
        raise RoutingRefused("A preset's name is up to 40 letters, digits, spaces, dashes or underscores.",
                             why)
    return save({}, presets={name: snap}, via=via, who=who)


class WebSettings:
    """The web chat's Settings screen: botcore's WebFrontend serves it at
    /api/settings/routing (ea-chat-bot.py registers it). A body with
    `preset` applies one (a name) or keeps the table in force as one
    ({"save": name, "note": text}); any other body saves the values."""

    def get(self) -> dict:
        return payload()

    def save(self, body: dict, who: dict | None = None) -> dict:
        p = body.get("preset")
        if isinstance(p, str):
            out = apply_preset(p, via="web", who=who)
            return {**payload(), "saved": True, "notes": out["notes"]}
        if isinstance(p, dict):
            save_preset(p.get("save"), p.get("note") or "", via="web", who=who)
            return {**payload(), "saved": True, "notes": []}
        if p is not None:
            raise RoutingRefused("Pick a preset by its name.", "preset takes a name or {save, note}")
        save(body.get("tasks"), hosted=body.get("hosted"), hosted_default=body.get("hosted_default"),
             via="web", who=who)
        return {**payload(), "saved": True}


# ── the doctor ────────────────────────────────────────────────────────

def doctor_row(*, cfg: dict | None = None) -> tuple[str, str, str]:
    """(PASS | WARN | FAIL, detail, fix) for ea-doctor's `model routing`
    row: each task's model now, and the local model's state."""
    cfg = _remote_cfg(cfg)
    source = _ea_config.get_routing_source()[1]
    try:
        data = payload(cfg=cfg, verbose=True)
    except SetUpUnread as e:
        return "FAIL", e.tech, f"remove {SET_UP_FILE}, or repair its owner and mode"
    by: dict[str, list[str]] = {}
    for r in data["rows"]:
        by.setdefault(r["effective"], []).append(r["task"])
    detail = "; ".join(f"{k}: {', '.join(by[k])}" for k in ("local", "mixed", "hosted") if k in by)
    if data["hosted_default_set"]:
        detail += f"; hosted default: {data['hosted_default']}"
    for m in hosted_models():
        on = [r["task"] for r in data["rows"] if r["hosted"] == m.key and not m.base]
        if on:
            detail += f"; hosted on {m.key}: {', '.join(on)}"
    loc = data["local"]
    detail += (f"; local model {loc['model']}: {loc['detail']}" if loc["configured"]
               else "; no local model")
    detail += f"; set up here: {', '.join(data['set_up']) or 'none'} ({source})"
    if source.startswith("refused"):
        return "FAIL", detail, ("routing.json must be the owner's, mode 0600, one JSON object; "
                                "remove it to read every task as auto")
    # thread_state is local by default and runs on the hosted model without
    # a local model, so it is no reason to warn.
    unready = [r["task"] for r in data["rows"] if r["value"] == "local"
               and r["effective"] != "local" and r["task"] != "thread_state"]
    if unready:
        return "WARN", detail, (f"{', '.join(unready)} set to local with no local model; "
                                "`remote_llm.py init` sets one up")
    if by.get("local") and loc["reachable"] is False:
        return "WARN", detail, "the local model does not answer; `remote_llm.py ping` checks it now"
    return "PASS", detail, ""


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help="the hosted model, then each task: the value, its hosted model "
                                    "(default or override), the model it runs on now, why")
    s.add_argument("--json", action="store_true")
    s.add_argument("--verbose", action="store_true",
                   help="the code's terms: the switches, the lanes, the local model's last error")
    p = sub.add_parser("set", help="write one task into the owner-private routing.json")
    p.add_argument("task", choices=list(TASKS))
    p.add_argument("value", choices=list(VALUES) + list(HOSTED),
                   help="local, hosted or auto, or a hosted provider for this task")
    sh = sub.add_parser("set-hosted", help="the hosted model for every task, or one task's override")
    sh.add_argument("model", nargs="?", choices=list(HOSTED),
                    help="hosted provider for tasks without an override, or for the task named by --task")
    sh.add_argument("--task", choices=list(TASKS), help="set an override for this task only")
    sh.add_argument("--if-not-chosen", action="store_true",
                    help="for setup: change nothing when a hosted model is chosen already")
    sh.add_argument("--clear-task", action="append", default=[], choices=list(TASKS),
                    help="drop this task's override, so it follows the hosted model again (repeatable)")
    pr = sub.add_parser("preset", help="list, apply or save a preset")
    pr.add_argument("action", choices=["list", "apply", "save"])
    pr.add_argument("name", nargs="?")
    pr.add_argument("--note", default="", help="save: one line on what the preset is for")
    h = sub.add_parser("harness", help="claude or codex: where run-agent.sh runs the agent's Claude lane")
    h.add_argument("--agent", required=True)
    su = sub.add_parser("set-up", help="the hosted models set up on this computer; or record one")
    su.add_argument("--json", action="store_true")
    one = su.add_mutually_exclusive_group()
    one.add_argument("--add", choices=list(HOSTED), help="setup put it here")
    one.add_argument("--remove", choices=list(HOSTED), help="it is not to be used here")
    one.add_argument("--look", choices=list(HOSTED), help="drop its record: the computer itself answers")
    ne = sub.add_parser("needs", help="exit 0 when the model is set up, else 3 with a plain reason")
    ne.add_argument("model", choices=list(HOSTED))
    a = ap.parse_args(argv)
    try:
        return _run(a, ap)
    except (SetUpUnread, NotSetUp) as e:
        # The plain words on stdout for a lane that posts them, exit 3.
        print(e.tech, file=sys.stderr)
        print(e)
        return 3


def _run(a, ap) -> int:
    """The verb `a` names (main)."""
    if a.cmd == "harness":
        print(harness(a.agent))
        return 0
    if a.cmd == "needs":
        need_set_up(a.model)
        return 0
    if a.cmd == "set-up":
        model = a.add or a.remove or a.look
        if model:
            try:
                mark_set_up(model, True if a.add else False if a.remove else None)
            except RoutingRefused as e:
                print(f"set-up refused: {e.tech}", file=sys.stderr)
                return 2
        up, marks = set_up(), set_up_marks()
        if a.json:
            print(json.dumps({"set_up": up, "recorded": marks}))
        else:
            for k in REGISTRY:
                print(f"{k}: {'set up' if k in up else 'not set up'}"
                      f"{' (recorded)' if k in marks else ''}")
        return 0
    if a.cmd == "preset":
        if a.action == "list":
            now = preset_now()
            for p in preset_list():
                print(f"{p['name']}{' (now)' if p['name'] == now else ''}: {p['label']}. {p['note']}".rstrip())
            return 0
        if not a.name:
            ap.error(f"preset {a.action} needs a name")
        try:
            if a.action == "apply":
                out = apply_preset(a.name)
                block, notes = out["block"], out["notes"]
            else:
                block, notes = save_preset(a.name, a.note), []
        except RoutingRefused as e:
            print(f"preset {a.action} refused: {e.tech}", file=sys.stderr)
            return 2
        print(json.dumps({"preset": a.name, "tasks": block["tasks"],
                          "hosted_default": block.get("hosted_default", ""),
                          "overrides": block["hosted"], "notes": notes}))
        return 0
    if a.cmd == "set-hosted":
        if not a.model and not a.clear_task:
            ap.error("set-hosted needs a model, --clear-task, or both")
        if a.task and not a.model:
            ap.error("--task needs a model")
        chosen = _block(None).get("hosted_default", "")
        if a.if_not_chosen and chosen:
            print(json.dumps({"hosted_default": chosen}))
            return 0
        hosted = {t: FOLLOW for t in a.clear_task}
        if a.task:
            hosted[a.task] = a.model
        try:
            block = save({}, hosted=hosted, hosted_default=None if a.task else a.model)
        except RoutingRefused as e:
            print(f"set-hosted refused: {e.tech}", file=sys.stderr)
            return 2
        print(json.dumps({"hosted_default": block.get("hosted_default", ""),
                          "overrides": block["hosted"], "hosted": hosted_map(block)}))
        return 0
    if a.cmd == "set":
        model = a.value in HOSTED
        try:
            block = save({} if model else {a.task: a.value},
                         hosted={a.task: a.value} if model else None)
        except RoutingRefused as e:
            print(f"set refused: {e.tech}", file=sys.stderr)
            return 2
        print(json.dumps({"task": a.task, "value": block["tasks"][a.task],
                          "hosted": hosted_model(a.task, routing=block)}))
        return 0
    data = payload(verbose=a.verbose)
    print(json.dumps(data, indent=2) if a.json else "\n".join(lines(data)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
