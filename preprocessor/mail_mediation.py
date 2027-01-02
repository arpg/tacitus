#!/usr/bin/env python3
"""Bot-mediated mail/calendar ops: keep send + the raw tokens out of the resident.

The resident EA and the scheduled agents run as the ``ea-bot`` user (the
prompt-injectable surface). This module is the IN half of the split (see
docs/mail-mediation-spec.md):

  * SAFE verbs (read / draft / reversible inbox state) are forwarded to a
    owner-side service (mail_mediator.py) that holds the tokens and executes them.
  * GATED verbs (send / calendar mutate) are refused for ea-bot outright; they
    run only owner-side after a button in the chat.

  * resident-net verbs (RESIDENT_NET: a page fetch, the site, Overleaf and
    doc-review git steps, a plugin's own script) hold no owner credential.
    The mediator runs one as the resident again, outside the sandbox of a
    Codex turn, which has no network. Only such a turn forwards them
    (``sandbox_forward``); everywhere else they run in place.

Each client (graph_actions.py, gmail_client.py, google_calendar_client.py,
drive_client.py) calls
``forward_or_none(...)`` as the first line of ``main()``. When mediation applies
it handles the call end-to-end (enqueue -> poll -> print -> exit) and NEVER
returns; otherwise it returns None and the client runs directly (the owner path, or
the whole feature disabled).

Trigger (``should_mediate``): ONLY for the ea-bot euid. The owner side never
mediates, it IS the mediator. ``EA_FORCE_MEDIATE=1`` forces it on for testing.

The off-switch, and why it is not a config flag
-----------------------------------------------
``ea-config.json`` is ea-bot-owned, so the resident could disable its own gate
by writing one brace. The resident's own config therefore does not decide. For
the ea-bot euid:

1. ``EA_FORCE_MEDIATE=1``            -> mediate (test hook).
2. An owner/root-owned off-switch       -> do not mediate. Either
   ``$EA_DIR/auth/mediation-disabled`` exists, or ``ea-config.json`` says
   ``enabled: false``, but EITHER is honoured only when the file AND its
   directory are un-writable by the current euid. An off-switch the resident
   can write is a bypass, not an off-switch.
3. ``MEDIATOR_UNIT`` exists          -> mediate. The systemd unit lives in
   root-owned ``/etc/systemd/system``; ea-bot can neither create nor remove it,
   so its presence is un-forgeable evidence that this host runs mediation.
   In Docker, which has no unit, the containers' own EA_MAIL_MEDIATION is it.
   An unreadable/malformed/absent config CANNOT turn that off (fail closed): if
   the mediator is down, SAFE verbs time out. A mail outage is the accepted
   failure mode; an open gate is not.
4. Otherwise                         -> honour ``enabled: true`` from the
   config. On a host with no mediator installed there is nothing to forward to
   and ea-bot holds the tokens anyway, so running direct is not a bypass.

To turn mediation off on a mediated host, use the owner-owned kill file:
``sudo -u <owner> touch ~ea-bot/.ea/auth/mediation-disabled`` (the auth directory is
owner-owned 0750, so ea-bot cannot create or remove entries in it), or remove the
systemd unit. ``enable-mail-mediation.sh --rollback`` flips the config flag,
which is advisory.
"""
from __future__ import annotations

import ast
import json
import os
import re
import stat
import sys
import time
import uuid
from pathlib import Path

try:
    import owner_trust as _owner_trust
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust

EA_DIR = _owner_trust.ea_dir()
QUEUE = EA_DIR / "state" / "mail-queue"
CONFIG = EA_DIR / "config" / "ea-config.json"

# Root-owned evidence that this host runs mediation. ea-bot cannot create or
# remove it (/etc/systemd/system is root:root 0755), which is what makes it a
# trustworthy on-switch where the ea-bot-owned config file is not.
# The root-owned service definition whose presence means "mediated, whatever
# the ea-bot-writable config says". On macOS the mediator is a LaunchDaemon
# (deploy/macos/install-services.sh); without this, the decision there fell
# through to the config flag, which ea-bot can set to false.
def _mediator_unit() -> Path:
    if sys.platform != "darwin":
        return Path("/etc/systemd/system/ea-mail-mediator.service")
    try:
        import launchd_labels
    except ImportError:
        from preprocessor import launchd_labels
    return launchd_labels.plist_path(launchd_labels.label("ea-mail-mediator"))


MEDIATOR_UNIT = _mediator_unit()
RESIDENT_USER = "ea-bot"

POLL_S = 0.35
TIMEOUT_S = 150  # ea-bot side: how long to wait for the owner-side service to answer

# What a chat turn is told of a read that the privacy check did not decide
# (mail_mediator._not_shown, mail_ask.ask). The user reads it, so it is one
# plain sentence, and it keeps the assistant from reporting mail as missing.
NOT_SHOWN = ("The {what} not shown, because the privacy check did not run; this does not mean that "
             "anything is missing, and asking again usually works.")

# ---- verb classification (validated against a month of production logs) ----
SAFE = {
    "graph_actions": {
        "search-mail", "list-mail", "get-message", "get-conversation",
        "get-event",
        "calendar-view", "resolve-contact",
        # Reads by person: the next meetings and the last one with the
        # people named, every calendar (calendar_people.events_with), and
        # whether a ledger row may be tied to one meeting (check-tie, the
        # check ledger.py --before-event runs owner-side). No write.
        "events-with", "check-tie",
        # Read-only: Teams 1:1 and group chats through Graph (Chat.Read).
        "get-teams-chats",
        # The listing and one file's bytes. scan-attachments is not here:
        # it parses a sender's PDF, so it runs in the resident's own
        # process and fetches through these two (attachment_reads.py).
        "get-attachments", "download-attachment",
        "get-gmail-draft",
        "create-draft", "create-reply", "update-draft", "delete-draft",
        "preflight-check", "attach-file", "create-forward",
        # Removes one attachment from a DRAFT; graph_actions refuses any
        # message that is not a draft, so mail received or sent keeps its
        # files.
        "remove-attachment",
        "archive-message", "archive-conversation", "snooze-message",
        # The read flag only, in place.
        "mark-read", "mark-unread",
        # Writes the categories list on one message: a label, nothing
        # leaves the mailbox.
        "set-categories",
        "wake-snoozed", "create-todo",
        # Releases ONE Outlook event that the EA itself placed as a hold:
        # graph_client.clear_hold deletes only an event carrying the "EA
        # Hold" category, shown as tentative, with no attendees, organised
        # by the user. Anything else is refused there, owner-side, so this is
        # not a route around the gated delete-event: a real meeting cannot
        # meet the check, and nothing it can delete notifies anyone.
        "clear-hold",
    },
    "gmail_client": {
        "search", "get-message", "get-thread", "get-draft",
        "create-draft", "update-draft", "delete-draft", "create-forward",
        "preflight-check", "mark-read", "mark-unread",
        # Adds files to an existing draft (the Gmail API has no attachment
        # endpoint, so the draft is rebuilt in place). --file is a
        # FILE_FLAGS input: staged through the owner-private directory and
        # confined to the allowed roots, as for the Outlook twin.
        "attach-file",
        # The reverse, on a draft too: the draft is rebuilt without the
        # named file part.
        "remove-attachment",
        # Reads of message content the Gmail MCP cannot fetch. The
        # --output path on download-attachment goes through OUTPUT_FLAGS
        # staging like its graph_actions twin, so the owner-side write is
        # confined to the allowed roots.
        "list-attachments", "download-attachment",
        # The account's recent drafts (ids and times): how the bot finds a
        # draft the Gmail MCP created, since the MCP journals nothing.
        "list-drafts",
    },
    # The unified mail CLI (issue #76): reads and draft writes on either
    # provider. Each write runs the provider verb's own code (DELEGATE).
    # describe-attachment is a read: an image on a message, inline ones
    # included, fetched and read as text by the owner's local image model
    # (remote-llm.json). Its --attachment-id is an ID_FLAGS value and its
    # --output an OUTPUT_FLAGS path (staged and delivered like
    # download-attachment's), written only outside sealed mail.
    # ask is a read too: one question about a message or a thread,
    # answered by the owner's local model from the whole text; the lane
    # gets the answer alone, in its keep level's terms (mail_ask.py).
    "mail_actions": {"search", "get-message", "get-draft", "mark-read", "mark-unread",
                     "create-draft", "create-reply", "update-draft", "delete-draft",
                     "create-forward", "preflight-check", "describe-attachment", "ask"},
    # list-ea-managed is a READ of the EA's own rule calendar; it returns the
    # event ids a later move or delete has to name. It grants no write:
    # create-event stays GATED apart from the attendee-less auto-hold
    # carve-out below.
    "google_calendar_client": {"get-events", "list-ea-managed"},
    # The Drive reader (drive_client.py) holds only the drive.readonly
    # scope: a file's text, a search, a copy of a file into the resident's
    # space (--output is an OUTPUT_FLAGS path, staged and delivered like a
    # mail attachment) and the list of signed-in accounts. Its sign-in
    # (`setup`) and the owner's `test` stay unmediated.
    "drive_client": {"read", "search", "download", "accounts"},
    # The solver only READS calendars (and writes a local decisions file); no
    # external send/mutate. Mediated so the resident (ea-bot, no token) can run
    # it: the owner-side mediator executes it with the token. Exactly the
    # subcommands scheduling_engine.py's argparse defines, since a verb with no
    # subparser dies in the mediator's argparse with exit 2.
    "scheduling_engine": {
        "propose-meeting", "validate-draft", "log-decision",
        "review-patterns",
        # Free/busy of named colleagues over one window (Graph getSchedule,
        # a read) plus the user's own events in it. The question the solver
        # cannot answer: "can these people make THIS slot", including a
        # slot the user already holds.
        "check-attendees",
        # One call for a reschedule request: the thread, the meeting(s) on
        # the calendar with that sender, the sender's history with the
        # user, solver options ranked by that history, and a recommendation.
        # Reads only (it runs propose-meeting and validate-draft under the
        # hood); the move itself still goes through the Reschedule button.
        "reschedule-brief",
    },
    # The tailnet route for an EA-built deck. `serve` and `off` are
    # tailscaled writes only the operator (the owner) may make, so they run
    # owner-side; deck_serve.py re-validates there (EA port range, the
    # listener must be ea-bot's, the path must not be another user's, no
    # Funnel on the node). There is no funnel verb anywhere, so a route
    # created this way is tailnet-only by construction. `read` runs one of
    # a fixed set of tailscale reads owner-side, so the EA's deck scripts
    # need no use of tailscaled's local API of their own.
    "deck_serve": {"serve", "off", "status", "read"},
    # Browser requests execute as the resident, never with owner credentials.
    # Without the owner-click token these verbs only stage a review card.
    # The clean worker environment never accepts a token from the request.
    "web_browser": {"read", "fill", "submit"},
    # Scheduling polls (poll_filler.py allowlists the poll sites itself).
    # Chromium cannot start in a Codex turn's sandbox, so the mediator runs
    # it as the resident outside it. A fill is ask-first, as on Claude.
    "poll_filler": {"read-poll", "fill-poll"},
    # The remote email writer. It reads the brief the resident staged, the
    # thread and the draft (reads the resident has already), sends them to
    # the remote endpoint the owner approved for all mail, and writes the
    # body back into the resident's state. Nothing leaves the mailbox, and
    # the endpoint key stays owner-side.
    "email_writer": {"write"},
    # A plugin card's one-time click token (plugin_cards.py). The bot mints
    # it into the owner-private directory after a click; a resident
    # executor's check comes here, and the mediator takes the token as the
    # owner. The verb reads and rewrites one owner-private file and
    # nothing else, so a resident that forges a token file in its own space
    # changes nothing.
    "plugin_cards": {"consume-token"},
    # The style refresh: a read of Sent Items with the owner's token, folded
    # into the profiles database in the resident's state (the owner's weekly
    # cron writes the same file). The resident gets the counts and the
    # touched addresses back, never a message.
    "style_profiles": {"sync"},
    # The chat-reads rule's answer for the asking run (turn_reads.py):
    # whether the bot's registry proves it a chat turn the owner started
    # (item_context.run_turn) and how far it reads each keep level. It
    # reads one owner-private file and the owner's setting, and answers
    # with that alone; the resident's ledger reads ask it before they show
    # a kept row. `said`: whether words are the owner's typed words in the
    # asking run's message, and whether it carried a pasted return block,
    # from the same registry (letters_work.py asks before a decision).
    "turn_reads": {"check", "said"},
}
GATED = {
    "graph_actions": {
        "send-draft", "send-gmail-draft", "schedule-send",
        "request-confirm", "send-chat",
        "create-event", "update-event", "delete-event",
    },
    "gmail_client": {"send-draft"},
    # The unified send runs the two above in its own process (mail_actions.DELEGATE).
    "mail_actions": {"send-draft"},
    # All three write the user's own Google calendars when the bot runs them
    # with a button token. The resident reaches them only through the
    # EA-Managed carve-out below.
    "google_calendar_client": {"create-event", "update-event", "delete-event"},
}

# ---- resident-net: the network a Codex turn's sandbox cuts off --------------
# A Codex turn runs its commands with the network off: the harness has no
# command allow list, so the closed network is what keeps a turn from
# sending data anywhere. The tools below need the network and hold no owner
# credential: a page read, a booking link read, and the git steps of the
# review, site and Overleaf clones, which use the resident's own keys. Inside that sandbox each one
# forwards its call (sandbox_forward), and the mediator starts the same tool
# again as the RESIDENT outside the sandbox: never as the owner, with no
# owner environment, token or file access. The call then has what a Claude
# turn's call of the same tool has, and nothing more.
#
# Kept apart from SAFE, whose verbs the mediator executes as the owner. A
# verb is listed only when its tool confines every path it writes; no path
# check runs here, since the sandbox's write roots are not the child's.
# tests/test_resident_net.py names the confinement of each path option.
# publish and push stay behind their button tokens. doc_review's `review`
# and `fetch` are not listed: in the sandbox they forward `prefetch` and
# then answer from the cache (or, for `fetch --doc`, from main as the
# clone now holds it), so `fetch --out` is written by the sandboxed
# process. `list` writes nothing.
RESIDENT_NET = {
    "fetch_url": {"fetch"},
    "booking_link": {"read", "propose"},
    "site_tools": {"status", "diff", "pull", "commit", "revert", "preview"},
    "overleaf_tools": {"clone", "status", "diff", "commit", "pull", "preview"},
    "doc_review": {"open", "update", "reply", "resolve", "status", "purge", "prefetch", "list"},
}
# A plugin's own script (plugin_run.py): the mediator runs it as the
# resident when the script is one a Claude turn may run (the plugin tool
# grants) and the call matches no denial.
PLUGIN_RUN_TOOL = "plugin_run"
PLUGIN_RUN_VERB = "run"
# Set by Codex in every command of a turn whose sandbox has no network.
SANDBOX_ENV = "CODEX_SANDBOX_NETWORK_DISABLED"
# Set by the mediator in the resident child it starts, so the child runs
# the verb and never forwards again.
RESIDENT_DIRECT_ENV = "EA_RESIDENT_DIRECT"
# What the mediator allows a resident child, and what the caller adds while
# it waits for the answer.
RESIDENT_NET_TIMEOUT_S = 300
PLUGIN_RUN_TIMEOUT_S = 600
RESIDENT_WAIT_MARGIN_S = 45
# The run id prefix of a Codex ghost (codex_harness.RUN_PREFIX), and the only
# resident-net verbs a ghost forwards: a ghost reads, and its git steps
# stay in its sandbox, where they stage or answer from the cache.
GHOST_RUN_PREFIX = "cron-ghost-codex-"
GHOST_RESIDENT_NET = {("fetch_url", "fetch")}

# ---- the limits of one kind of run ------------------------------------------
# The mediator applies these to every harness, by what it can prove of the
# run behind a request (mail_mediator._standing), never by the run's label.
#
# The request field that carries the proof of a run the owner's side started
# with no chat turn behind it (owner_runs.py). Proof only when the owner's
# file names the token.
OWNER_RUN_FIELD = "owner_run"
# The verbs that write a draft: refused when the owner's drafting switch is
# off (ea_config.profile_features). The same verbs as
# scripts/disallowed-tools.no-drafting.txt, which a Claude run gets too;
# tests/test_mediator_run_limits.py compares the two.
DRAFTING_VERBS = {
    "graph_actions": {"create-draft", "create-reply", "update-draft", "create-forward"},
    "gmail_client": {"create-draft", "update-draft", "create-forward"},
    "mail_actions": {"create-draft", "create-reply", "update-draft", "create-forward"},
}
DRAFTING_OFF = ("drafting is off in this install's settings, so no draft was written. "
                "Put the text in your reply instead, and do not try another drafting command.")
# The resident-net tools a scheduled run has: a page read and a booking link
# (run-agent.sh grants a Claude one the same). The git steps of the
# sites, the Overleaf projects and the review pull requests are for a run
# the owner asked for. A plugin's script goes by its own grants.
SCHEDULED_RESIDENT_NET = {"fetch_url", "booking_link"}
# The SAFE verbs a scheduled run does not have: putting a deck on the
# owner's network, or taking it off, is a step the owner asks for. No
# launcher of a scheduled run grants the tool to a Claude one.
SCHEDULED_REFUSED = {"deck_serve": {"serve", "off"}}
# The verbs that change nothing, for a run that may only read (the reply
# check). An explicit list: a verb added to SAFE or RESIDENT_NET is refused
# there until it is named here, and tests/test_mediator_run_limits.py fails
# until it is named here or among the writes it lists.
READ_VERBS = {
    "graph_actions": {"search-mail", "list-mail", "get-message", "get-conversation", "get-event",
                      "calendar-view", "resolve-contact", "events-with", "check-tie",
                      "get-teams-chats", "get-attachments", "download-attachment",
                      "get-gmail-draft", "preflight-check"},
    "gmail_client": {"search", "get-message", "get-thread", "get-draft", "preflight-check",
                     "list-attachments", "download-attachment", "list-drafts"},
    "mail_actions": {"search", "get-message", "get-draft", "preflight-check",
                     "describe-attachment", "ask"},
    "google_calendar_client": {"get-events", "list-ea-managed"},
    "drive_client": {"read", "search", "download", "accounts"},
    "scheduling_engine": {"propose-meeting", "validate-draft", "review-patterns",
                          "check-attendees", "reschedule-brief"},
    "deck_serve": {"status", "read"},
    "web_browser": {"read"},
    "poll_filler": {"read-poll"},
    "turn_reads": {"check", "said"},
    "fetch_url": {"fetch"},
    "booking_link": {"read", "propose"},
    "site_tools": {"status", "diff"},
    "overleaf_tools": {"status", "diff"},
    "doc_review": {"status", "list", "prefetch"},
}
# An owner plugin says in its manifest whether a verb only reads
# (owner_hooks.verbs `reads`, kept in the owner's lock). For a verb with no
# such word, a name that begins so is taken as a read.
PLUGIN_READ_PREFIXES = ("get-", "list-", "read-", "search", "check-", "download-")


def is_read(tool: str, verb: str) -> bool:
    """True for a verb that changes nothing (READ_VERBS)."""
    if is_plugin_tool(tool):
        said = _plugin_verb_spec(tool, verb).get("reads")
        return said if isinstance(said, bool) else str(verb).startswith(PLUGIN_READ_PREFIXES)
    return verb in READ_VERBS.get(tool, set())


def is_drafting(tool: str, verb: str) -> bool:
    return verb in DRAFTING_VERBS.get(tool, set())

# The SAFE verbs that change an existing draft, and the option that names
# the draft. The mediator holds that draft's lock (draft_lock.py) while the
# verb runs, and a send holds it from its content check to the send, so no
# edit lands between the two. None: the verb finds its draft itself
# (create-reply revises the EA's draft in the thread), so it holds the whole
# mailbox. tests/test_send_content_binding.py keeps this table in step with
# the verbs whose code writes a draft.
DRAFT_EDIT_VERBS = {
    "graph_actions": {
        "update-draft": "--message-id", "attach-file": "--message-id",
        "remove-attachment": "--message-id", "delete-draft": "--message-id",
        "create-reply": None,
    },
    "gmail_client": {
        "update-draft": "--draft-id", "attach-file": "--draft-id",
        "remove-attachment": "--draft-id", "delete-draft": "--draft-id",
    },
    # create-reply runs graph_actions create-reply on Outlook (None, as there).
    "mail_actions": {
        "update-draft": "--draft-id", "delete-draft": "--draft-id", "create-reply": None,
    },
}


def draft_lock_scope(tool: str, verb: str, argv: list[str]):
    """None when the verb changes no draft, else (draft ids, whole mailbox)
    for draft_lock.hold. Every value the naming option carries is locked;
    a draft-changing verb with no such value holds the whole mailbox."""
    verbs = DRAFT_EDIT_VERBS.get(tool) or {}
    if verb not in verbs:
        return None
    flag = verbs[verb]
    if flag is None:
        return [], True
    ids = []
    for i, a in enumerate(argv or []):
        if a == flag and i + 1 < len(argv):
            ids.append(str(argv[i + 1]))
        elif a.startswith(flag + "="):
            ids.append(a[len(flag) + 1:])
    ids = [x for x in ids if x.strip()]
    return (ids, False) if ids else ([], True)

# File-path flags whose value must stay inside ea-bot's own dirs, so a
# owner-executed op cannot be steered to read/write owner or system files.
FILE_FLAGS = {"--output", "--body-file", "--path", "--file", "--screenshot",
              "--attachment", "--out", "--dest", "--input", "--brief-file",
              "--available-file"}
# The subset the CHILD WRITES (everything else it reads). The mediator stages
# both directions through an owner-private directory rather than handing the child
# an ea-bot-controlled path at all; see mail_mediator._stage_paths. `--output`
# (download-attachment on graph_actions and gmail_client, describe-attachment
# on mail_actions, drive_client download) and email_writer's `--out` exist on
# a mediated CLI today; the rest are forward-looking, and an over-broad list
# is inert.
OUTPUT_FLAGS = {"--output", "--out", "--dest", "--screenshot"}

# ---- the options each mediated verb's parser defines ------------------------
# FILE_FLAGS match by exact spelling, so a spelling argparse reads as a file
# option and this module does not (an abbreviation such as --body-f, an alias,
# a short form) would skip path confinement. Every mediated parser sets
# allow_abbrev=False, and sanitize() refuses any option token that is not an
# exact option of the verb's own parser. The option set is read from the
# source of the tool the request names, beside this module: the file the
# owner-side mediator executes, so the set cannot drift from the parser.
# tests/test_mail_mediation.py checks the set against the parser argparse
# builds.
_TOOL_DIR = Path(__file__).resolve().parent
_PARSER_FUNCS = {"ArgumentParser", "add_parser"}
_GROUP_FUNCS = {"add_argument_group", "add_mutually_exclusive_group"}
# argparse reads a one-dash token that looks like this as a value.
_NEGATIVE_NUMBER = re.compile(r"^-\d+$|^-\d*\.\d+$")
_OPTIONS_CACHE: dict[str, tuple[tuple, tuple[dict, dict]]] = {}
# The argparse actions that keep every use of their option. Any other action
# keeps the last use only, while a check that reads argv may read the first:
# so a repeat of such an option is refused (option_error).
_REPEATABLE_ACTIONS = {"append", "append_const", "extend", "count"}


def _str_literal(node, consts: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    return None


class _ParserScan(ast.NodeVisitor):
    """Collect {verb: {option spelling: every spelling of that option}} from
    the add_subparsers / add_parser / add_argument calls in one module.

    A verb whose options are not all string literals (a computed flag name,
    parents=, **kwargs) lands in `unreadable`, and the caller refuses it."""

    def __init__(self, consts: dict[str, str]):
        self.consts = consts
        self.verbs: dict[str, dict[str, frozenset]] = {}
        # the spellings of the options argparse lets repeat (_REPEATABLE)
        self.repeatable: dict[str, set[str]] = {}
        self.unreadable: set[str] = set()
        # one (parser variable -> verbs, subparsers variables) per scope
        self._scopes: list[tuple[dict[str, tuple], set[str]]] = [({}, set())]

    def visit_FunctionDef(self, node):
        self._scopes.append(({}, set()))
        self.generic_visit(node)
        self._scopes.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def _receiver_verbs(self, node) -> tuple:
        """The verbs a parser expression stands for, () when it is none."""
        if isinstance(node, ast.Name):
            return self._scopes[-1][0].get(node.id, ())
        if isinstance(node, ast.Call):
            return self._add_parser_verbs(node)
        return ()

    def _add_parser_verbs(self, call) -> tuple:
        f = call.func
        if not (isinstance(f, ast.Attribute) and f.attr == "add_parser"
                and isinstance(f.value, ast.Name)
                and f.value.id in self._scopes[-1][1]):
            return ()
        names = [_str_literal(call.args[0], self.consts)] if call.args else []
        add_help = True
        bad = False
        for kw in call.keywords:
            if kw.arg is None or kw.arg == "parents":
                bad = True
            elif kw.arg == "aliases":
                if isinstance(kw.value, (ast.List, ast.Tuple)):
                    names += [_str_literal(e, self.consts) for e in kw.value.elts]
                else:
                    bad = True
            elif kw.arg == "add_help":
                add_help = not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
        if not names or None in names:
            return ()
        for verb in names:
            if verb not in self.verbs:
                self.verbs[verb] = {}
                if add_help:
                    self._add(verb, ("-h", "--help"))
            if bad:
                self.unreadable.add(verb)
        return tuple(names)

    def _add(self, verb: str, spellings):
        group = frozenset(spellings)
        for s in spellings:
            self.verbs[verb][s] = group

    def visit_Assign(self, node):
        self.generic_visit(node)
        parsers, subs = self._scopes[-1]
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        value = node.value
        verbs: tuple = ()
        is_subs = False
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
            attr = value.func.attr
            if attr == "add_subparsers":
                is_subs = True
            elif attr == "add_parser":
                verbs = self._add_parser_verbs(value)
            elif attr in _GROUP_FUNCS:
                verbs = self._receiver_verbs(value.func.value)
        for name in targets:
            subs.discard(name)
            parsers.pop(name, None)
            if is_subs:
                subs.add(name)
            elif verbs:
                parsers[name] = verbs

    def visit_Call(self, node):
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "add_parser":
            self._add_parser_verbs(node)
        elif isinstance(f, ast.Attribute) and f.attr == "add_argument":
            verbs = self._receiver_verbs(f.value)
            if verbs:
                flags = [_str_literal(a, self.consts) for a in node.args]
                bad = (None in flags or any(isinstance(a, ast.Starred) for a in node.args)
                       or any(kw.arg is None for kw in node.keywords))
                spellings = [s for s in flags if s and s.startswith("-")]
                action = next((kw.value for kw in node.keywords if kw.arg == "action"), None)
                # Only a literal action names a repeatable one; any other
                # action (store, store_true, a class) keeps its last value,
                # so a repeat of it is refused.
                repeats = (isinstance(action, ast.Constant)
                           and action.value in _REPEATABLE_ACTIONS)
                for verb in verbs:
                    if bad:
                        self.unreadable.add(verb)
                    elif spellings:
                        self._add(verb, spellings)
                        if repeats:
                            self.repeatable.setdefault(verb, set()).update(spellings)
        self.generic_visit(node)


def _module_constants(tree) -> dict[str, str]:
    consts = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            consts[node.targets[0].id] = node.value.value
    return consts


def _scan_parsers_full(source: str) -> tuple[dict, dict]:
    """({verb: options or None}, {verb: repeatable spellings}) for one module."""
    tree = ast.parse(source)
    scan = _ParserScan(_module_constants(tree))
    scan.visit(tree)
    opts = {verb: (None if verb in scan.unreadable else o)
            for verb, o in scan.verbs.items()}
    return opts, {verb: frozenset(s) for verb, s in scan.repeatable.items()}


def _scan_parsers(source: str) -> dict:
    return _scan_parsers_full(source)[0]


def _tool_scan(tool: str) -> tuple[dict, dict] | None:
    """The parser scan of a core tool's source, cached by file identity."""
    if tool not in SAFE and tool not in GATED and tool not in RESIDENT_NET:
        return None
    path = _TOOL_DIR / f"{tool}.py"
    try:
        st = path.stat()
        key = (st.st_ino, st.st_size, st.st_mtime_ns)
        cached = _OPTIONS_CACHE.get(tool)
        if cached is None or cached[0] != key:
            cached = (key, _scan_parsers_full(path.read_text()))
            _OPTIONS_CACHE[tool] = cached
    except (OSError, SyntaxError, ValueError):
        return None
    return cached[1]


def parser_options(tool: str, verb: str) -> dict[str, frozenset] | None:
    """{option spelling: all spellings of that option} for one core verb, or
    None when the tool or verb is unknown or its parser cannot be read."""
    scan = _tool_scan(tool)
    return None if scan is None else scan[0].get(verb)


def repeatable_options(tool: str, verb: str) -> frozenset:
    """The spellings of the options of one core verb that argparse lets
    repeat (append, append_const, extend, count). Every other option keeps
    only its last value, so option_error refuses a second use of it."""
    scan = _tool_scan(tool)
    return frozenset() if scan is None else scan[1].get(verb, frozenset())


def _option_name(token: str) -> str | None:
    """The option argparse would look up for one argv token, or None when it
    reads the token as a value."""
    if not token.startswith("-") or token == "-":
        return None
    name = token.partition("=")[0]
    if " " in name:
        return None                      # argparse reads it as a value
    if not token.startswith("--") and _NEGATIVE_NUMBER.match(token):
        return None
    return name


def option_error(tool: str, verb: str, argv: list[str]) -> str | None:
    """Refuse any option token that is not an exact option of the verb's
    parser, any spelling of a file option other than its FILE_FLAGS one, and
    a second use of any option that is not an append option of that parser
    (argparse acts on the last use, a check may read another). Refused,
    never rewritten.

    The request's verb field is what the allowlist checked, and argparse
    takes the subcommand from argv, so argv[0] must be that verb exactly.
    Then nothing comes before the subcommand, so no option of the tool's
    top-level parser can be set, and every later token goes to the verb's
    own subparser."""
    if not verb or verb.startswith("-") or not argv or argv[0] != verb:
        first = argv[0] if argv else ""
        return (f"argv starts with {first!r}, not the verb {verb!r} the request "
                f"declares")
    if is_plugin_tool(tool):
        # The plugin's parser is not readable here. An abbreviation of a file
        # flag is a strict prefix of it, so that is what is refused.
        for token in argv[1:]:
            name = _option_name(token)
            if name and name.startswith("--") and name not in FILE_FLAGS and any(
                    f.startswith(name) for f in FILE_FLAGS):
                return (f"option {name!r} abbreviates a file option; "
                        f"spell file options in full")
        return None
    opts = parser_options(tool, verb)
    if opts is None:
        return f"cannot read the options of '{tool} {verb}' from its parser"
    repeatable = repeatable_options(tool, verb)
    seen: set[frozenset] = set()
    for token in argv[1:]:
        name = _option_name(token)
        if name is None:
            continue
        spellings = opts.get(name)
        if spellings is None:
            return (f"{name!r} is not an option of '{tool} {verb}' "
                    f"(options are spelled in full)")
        if name not in FILE_FLAGS and spellings & FILE_FLAGS:
            return (f"{name!r} names a file; spell it "
                    f"{sorted(spellings & FILE_FLAGS)[0]}")
        # argparse keeps the last use of a plain option; a check that reads
        # argv could read another one. One use each, unless it appends.
        if spellings in seen and not (spellings & repeatable):
            return (f"{name!r} is given more than once; '{tool} {verb}' takes "
                    f"one value for it")
        seen.add(spellings)
    return None


# The verb the mediator checked, in the environment of the child it starts.
# The child's own parser then confirms it resolved that verb
# (check_child_parse), so the check runs on the real parser at the point
# that executes as the owner.
MEDIATED_VERB_ENV = "EA_MEDIATED_VERB"

# The Graph breaker lane (retry_policy.GRAPH_LANE_ENV). A request carries
# its caller's; the mediator gives the child "background" only when the
# request says so, and "interactive" otherwise: its SAFE ops run on the
# owner's behalf.
GRAPH_LANE_ENV = "EA_GRAPH_LANE"


def child_graph_lane(requested) -> str:
    """The lane the mediator's child runs in for a request's `lane` field."""
    return "background" if requested == "background" else "interactive"


def check_child_parse(parser, args) -> bool:
    """Call right after parse_args() in a mediated tool. In a child the
    mediator started, exit 2 unless argparse resolved the verb the mediator
    checked and left every top-level option at its default. Elsewhere it
    does nothing. The variable is removed after the check, so a process this
    one starts is not held to its verb. Returns True in a mediated child
    (the mediator holds its draft lock), else False."""
    want = os.environ.pop(MEDIATED_VERB_ENV, None)
    if want is None:
        return False
    import argparse
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    got = getattr(args, subs[0].dest, None) if subs else None
    own = set()
    if subs and got in subs[0].choices:
        own = {a.dest for a in subs[0].choices[got]._actions}
    changed = [a.dest for a in parser._actions
               if not isinstance(a, (argparse._HelpAction, argparse._SubParsersAction))
               and a.dest not in own and getattr(args, a.dest, a.default) != a.default]
    if got != want or changed:
        print(json.dumps({"status": "error", "message": (
            f"mediator refused: it checked '{want}' and the parser resolved {got!r}"
            + (f" with top-level options {changed}" if changed else ""))}),
            file=sys.stderr)
        sys.exit(2)
    return True


# The draft lock an owner-side CLI run holds (hold_owner_draft_lock). It is
# released when the process exits and its descriptors close.
_OWNER_CLI_LOCK = None


def hold_owner_draft_lock(tool: str, verb: str, argv: list[str], *, mediated: bool) -> None:
    """Call right after check_child_parse() in graph_actions, gmail_client and
    mail_actions.
    An owner-side run of a draft-changing verb that the mediator did not
    start (the bot, the remote briefing, a cron) takes the same draft lock
    the mediator takes for the resident (draft_lock_scope), and holds it
    until the process exits, so no owner-side edit lands between a send's
    content check and the send. Busy: exit 3 with nothing changed. A
    mediated child (the mediator holds the lock) and the resident's side
    (owner_side() is False) take none."""
    global _OWNER_CLI_LOCK
    if mediated or _OWNER_CLI_LOCK is not None or not owner_side():
        return
    scope = draft_lock_scope(tool, verb, argv)
    if scope is None:
        return
    try:
        import draft_lock
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import draft_lock
    held = draft_lock.hold(scope[0], whole_mailbox=scope[1])
    try:
        held.__enter__()
    except draft_lock.Busy:
        print(json.dumps({"status": "error", "message": (
            "the draft is being sent; nothing was changed. Try again in a minute.")}),
            file=sys.stderr)
        sys.exit(3)
    _OWNER_CLI_LOCK = held


def _allowed_roots() -> list[Path]:
    # Every root here is a directory ea-bot already owns and writes at will, so
    # an owner-executed write into one grants the resident nothing it could not do
    # itself. What stays out is the point: auth/ (the owner-owned tokens),
    # config/, and everything outside EA_DIR.
    # research/ is the folder the owner and the EA both write (the owner's
    # research tree symlinks into it), so a letter or figure kept there can
    # go on a draft without a copy. exports/ holds the EA's own screenshots
    # and exports, and the deck workspace (the deck plugin: EA_DECKS_ROOT, else
    # <resident home>/presentations) holds the PDFs it builds: a poster or
    # a deck goes on a draft from where it was built, since the lane has no
    # copy command. letters/ holds the letters the EA writes for the owner
    # (docs/ea/letters.md): the PDF goes on the email that submits it, or
    # into a portal's upload, from its case folder, and the request's files
    # are saved there.
    decks = Path(os.environ.get("EA_DECKS_ROOT") or (EA_DIR.parent / "presentations"))
    return [EA_DIR / "uploads", EA_DIR / "receipts", EA_DIR / "docs",
            EA_DIR / "research", EA_DIR / "state", EA_DIR / "exports", EA_DIR / "letters",
            decks, Path("/tmp")]


# Owner-zone plugin verbs travel as tool "plugin:<name>" (plugin_verbs.py,
# docs/plugins.md). Their class comes from the owner's plugin lock, which
# only an owner process can read. The resident's shim forwards them, and
# the mediator, an owner process, decides.
PLUGIN_TOOL_PREFIX = "plugin:"


def is_plugin_tool(tool: str) -> bool:
    return isinstance(tool, str) and tool.startswith(PLUGIN_TOOL_PREFIX)


def _plugin_verb_class(tool: str, verb: str) -> str | None:
    """None for a core tool. For a plugin tool: "forward" in a resident
    process, else the verb's class in the owner's lock ("safe" or "gated"),
    or "" when the lock does not declare it."""
    if not is_plugin_tool(tool):
        return None
    try:
        import owner_trust
        if not owner_trust.is_owner_process():
            return "forward"
    except Exception:
        return ""
    return str(_plugin_verb_spec(tool, verb).get("class") or "")


def _plugin_verb_spec(tool: str, verb: str) -> dict:
    """What the owner's lock says of a plugin tool's verb, {} for nothing."""
    try:
        import plugin_registry
        return plugin_registry.owner_verb(tool[len(PLUGIN_TOOL_PREFIX):], verb) or {}
    except Exception:
        return {}


def is_safe(tool: str, verb: str) -> bool:
    cls = _plugin_verb_class(tool, verb)
    if cls is not None:
        return cls in ("safe", "forward")
    return verb in SAFE.get(tool, set())


def is_gated(tool: str, verb: str) -> bool:
    cls = _plugin_verb_class(tool, verb)
    if cls is not None:
        return cls == "gated"
    return verb in GATED.get(tool, set())


# --- Scoped un-gated exception: EA-Managed calendar auto-holds --------------
# The resident may create attendee-less events on ONE dedicated calendar
# WITHOUT a Slack button (a personal hold that emails no one). Every other
# calendar write -- the primary calendar, or anything carrying attendees --
# stays GATED (button-required), so this does not broaden what the EA can do to
# the user's real calendar. Enforced here (the trust boundary) on BOTH the
# ea-bot shim and the owner-side mediator.
#
# Which calendar that is comes from the owner-private <private_dir>/calendars.json
# ({"ea_managed_calendar_id": "<calendar-id>@group.calendar.google.com",
#   "ea_managed_account": "<the Google account that holds it>"}), written by
# `owner_trust.py seed --calendar` from the values the installer put in
# scheduling-preferences.json. The config file is the resident's own, so an
# owner process never takes the id from it: the resident could otherwise point
# the un-gated path at the user's real calendar. Only a process known to be
# the resident (its euid, or a scratch EA tree in a test) uses the config
# value, as a hint for its own pre-check; the mediator decides.
CALENDARS_FILE = "calendars.json"
# Set in the environment of a child the mediator starts. It only ever moves
# a process to the owner side, which fails closed, so anyone may set it.
OWNER_SIDE_ENV = "EA_CALENDAR_OWNER_SIDE"


def owner_side() -> bool:
    """True unless this process is known to be the resident's side: its euid
    is the resident user, or it runs on a scratch EA tree (a test) and is not
    an owner process. An owner process that owner_trust.is_owner_process()
    misclassifies (a private directory it cannot lstat, a single-home
    layout) runs on the install tree, so it lands here, on the side that
    reads only the owner-private file. An unknown answer counts as owner
    side."""
    if os.environ.get(OWNER_SIDE_ENV) == "1":
        return True
    try:
        import owner_trust
        if owner_trust.is_owner_process():
            return True
        if _is_resident():
            return False
        return owner_trust.on_install_tree()
    except Exception:
        return True


def owner_calendars() -> dict:
    """The owner-private calendars.json, or {} when it is missing or fails
    the owner checks (then no calendar write is un-gated)."""
    import owner_trust
    path = owner_trust.private_dir() / CALENDARS_FILE
    try:
        data = json.loads(owner_trust.read_owner_file(path))
    except FileNotFoundError:
        return {}
    except (owner_trust.OwnerTrustError, OSError, ValueError) as e:
        owner_trust._warn_once(f"{path} refused, no calendar write is un-gated: {e}")
        return {}
    return data if isinstance(data, dict) else {}


def owner_ea_managed_calendar_id() -> str:
    """The EA-Managed calendar id from the owner-private calendars.json, and
    nothing else: "" without it. Every owner-side check uses this."""
    return str(owner_calendars().get("ea_managed_calendar_id") or "").strip()


def ea_managed_account() -> str:
    """The Google account that holds the EA-Managed calendar, or "".

    Owner side (owner_side()): `ea_managed_account` in the owner-private
    calendars.json, and nothing else. Resident side: the account in the
    resident's scheduling-preferences.json, a hint."""
    if owner_side():
        return str(owner_calendars().get("ea_managed_account") or "").strip()
    try:
        cfg = json.loads((EA_DIR / "config" / "scheduling-preferences.json").read_text())
        ea = cfg.get("ea_managed_calendar") if isinstance(cfg, dict) else None
        return str((ea or {}).get("email") or "").strip() if isinstance(ea, dict) else ""
    except (OSError, ValueError):
        return ""


def ea_managed_calendar_id() -> str:
    """The one Google calendar the resident may write without a button, or
    "" when none is configured (then no calendar write is un-gated).

    Owner side (owner_side()): the owner-private calendars.json, and nothing
    else. Resident side: the id in the resident's scheduling-preferences.json,
    else EA_MANAGED_CALENDAR_ID from the environment (tests)."""
    if owner_side():
        return owner_ea_managed_calendar_id()
    try:
        cfg = json.loads((EA_DIR / "config" / "scheduling-preferences.json").read_text())
        ea = cfg.get("ea_managed_calendar") if isinstance(cfg, dict) else None
        hint = str((ea or {}).get("calendar_id") or "").strip() if isinstance(ea, dict) else ""
    except (OSError, ValueError):
        hint = ""
    return hint or os.environ.get("EA_MANAGED_CALENDAR_ID", "").strip()


def _flag_value(argv: list[str], name: str) -> str | None:
    """The value of the LAST use of `name`, the one argparse keeps, or None.
    option_error also refuses a repeated option that is not an append
    option, so a checked request carries one value for such a flag."""
    found = None
    for i, a in enumerate(argv):
        if a == name:
            found = argv[i + 1] if i + 1 < len(argv) else ""
        elif a.startswith(name + "="):
            found = a[len(name) + 1:]
    return found


# The three google verbs that may touch the EA-Managed calendar un-gated.
# None of them may carry attendees.
_EA_MANAGED_VERBS = {"create-event", "update-event", "delete-event"}


def is_ea_managed_autohold(tool: str, verb: str, argv: list[str], *,
                           owner: bool = False) -> bool:
    """True for a google create/update/delete-event that targets ONLY the
    EA-Managed calendar, the calendar writes allowed un-gated.

    These verbs are not simply added to SAFE, because SAFE takes no argv and
    would let the verb name alone authorise a write to the user's real
    calendar. The check stays here, where the calendar id is visible, so the
    boundary is enforced on the ea-bot shim AND the owner-side mediator.
    google_calendar_client._require_ea_managed refuses every other calendar a
    third time. The mediator passes `owner`, so its check reads the
    owner-private id whatever this process looks like.
    """
    if tool != "google_calendar_client" or verb not in _EA_MANAGED_VERBS:
        return False
    # A confirm token selects the client's button path, which writes the
    # account's own calendar. Only the bot mints one, and the resident never
    # carries one.
    if _flag_value(argv, "--confirm-token") is not None:
        return False
    ea = owner_ea_managed_calendar_id() if owner else ea_managed_calendar_id()
    if not ea:
        # No calendar is configured on this side: nothing is un-gated.
        return False
    cal = _flag_value(argv, "--calendar-id")
    if verb == "create-event":
        # create-event defaults to the account's PRIMARY calendar, so the
        # EA-Managed id has to be named for the write to be a hold at all.
        if cal != ea:
            return False
    elif cal is not None and cal != ea:
        # update-event and delete-event default to EA-Managed in the client
        # and refuse every other calendar there (_require_ea_managed), so
        # the flag-less form the scheduling skill documents is the hold path.
        # An explicit other calendar is refused here as before.
        return False
    # Defence in depth: an EA-Managed write never carries attendees.
    if any(_flag_value(argv, flag) is not None
           for flag in ("--attendees", "--attendee", "--optional-attendees")):
        return False
    return True


def is_resident_net(tool: str, verb: str) -> bool:
    """True for a call the mediator runs as the resident outside a Codex
    turn's sandbox: a RESIDENT_NET verb, or a plugin script run."""
    if tool == PLUGIN_RUN_TOOL:
        return verb == PLUGIN_RUN_VERB
    return verb in RESIDENT_NET.get(tool, set())


def is_allowed(tool: str, verb: str, argv: list[str], *, owner: bool = False) -> bool:
    """The full un-gated allowlist: SAFE verbs, the EA-Managed auto-hold and
    the calls that run as the resident (RESIDENT_NET, a plugin script).
    The mediator passes `owner` (is_ea_managed_autohold)."""
    return (is_safe(tool, verb) or is_resident_net(tool, verb)
            or is_ea_managed_autohold(tool, verb, argv, owner=owner))


def _config_state() -> bool | None:
    """Tri-state read of ``mail_mediation.enabled``.

    True / False as configured, None when the file is missing, unreadable,
    malformed, or carries no such key. Callers must NOT collapse None to False;
    that is a fail-open, since ea-bot owns the config file.
    """
    try:
        cfg = json.loads(CONFIG.read_text())
    except Exception:
        return None
    if not isinstance(cfg, dict):
        return None
    v = cfg.get("mail_mediation")
    if isinstance(v, dict):
        v = v.get("enabled")
    return None if v is None else bool(v)


def _resident_can_write(path: Path) -> bool:
    """True if the RESIDENT user could write `path` (unknown counts as yes).

    Deliberately not "can I write it": an owner-side caller asking whether the
    off-switch is trustworthy needs to know whether *ea-bot* could have flipped
    it, not whether the owner could. A statement the resident can rewrite is not an
    authority over the resident.
    """
    import grp
    import pwd
    try:
        st = os.stat(path)
    except OSError:
        return True
    try:
        pw = pwd.getpwnam(RESIDENT_USER)
    except Exception:
        # No resident user on this host (a dev box, a bare CI runner): no
        # resident could have written anything, so only a file anyone may
        # write counts; the caller's own files are the caller's authority.
        return bool(st.st_mode & stat.S_IWOTH)
    if st.st_uid == pw.pw_uid:
        return bool(st.st_mode & stat.S_IWUSR)
    gids = {pw.pw_gid}
    try:
        gids |= {g.gr_gid for g in grp.getgrall() if RESIDENT_USER in g.gr_mem}
    except Exception:
        pass
    if st.st_gid in gids:
        return bool(st.st_mode & stat.S_IWGRP)
    return bool(st.st_mode & stat.S_IWOTH)


def _authoritative(path: Path) -> bool:
    """True when `path` states something the resident could not have written."""
    try:
        if not path.exists():
            return False
    except OSError:
        return False
    return not (_resident_can_write(path) or _resident_can_write(path.parent))


def _trusted_off_switch() -> bool:
    """True only when an authority the resident CANNOT forge says 'off'."""
    kill = EA_DIR / "auth" / "mediation-disabled"
    if _authoritative(kill):
        return True
    return _config_state() is False and _authoritative(CONFIG)


def _is_resident() -> bool:
    """True when this process runs as the prompt-injectable resident user."""
    try:
        import pwd
        return os.geteuid() == pwd.getpwnam(RESIDENT_USER).pw_uid
    except Exception:
        return False


def _mediator_installed() -> bool:
    """Evidence of mediation that is not the resident's to write: the
    service's unit or, in Docker, which has no unit, the setting compose.yaml
    gives every container (on, unless EA_MAIL_MEDIATION is 0). The image's
    sudo rule keeps it for a process started as the resident."""
    return MEDIATOR_UNIT.exists() or (os.environ.get("EA_CONTAINER") == "docker"
                                      and os.environ.get("EA_MAIL_MEDIATION") != "0")


def mediation_active_for_resident() -> bool:
    """Is the resident mediated on this host? Answerable from EITHER side.

    Fail CLOSED: an unreadable, malformed or absent config does not disable the
    gate. Owner-side callers that read the ea-bot-owned config directly and
    honour ``enabled: false`` from it can be talked into handing the resident
    GRAPH_CLIENT_SECRET; they should call this instead.
    """
    if _trusted_off_switch():
        return False
    if _mediator_installed():
        return True             # installed -> mediate, whatever the config says
    return _config_state() is True


def should_mediate() -> bool:
    """True only for the ea-bot user, unless owner/root explicitly says otherwise.

    See the module docstring for the full decision order.
    """
    if os.environ.get("EA_FORCE_MEDIATE") == "1":
        return True
    if not _is_resident():
        return False            # the owner side executes; it never forwards
    return mediation_active_for_resident()


# The path check's three answers (path_place). A path a caller names is
# confined when it lies inside an allowed root once every link on the way is
# resolved, AND this process saw every part of it that exists, so it can
# prove where the path lands. A part it may not look at (a folder it may
# not search, a link loop, a link to nothing) is UNSEEN, and UNSEEN refuses.
# The check reads only os.lstat and os.path.realpath(strict=True), whose
# errors are the same on every supported Python: Path.is_symlink() raised
# PermissionError up to 3.12 and returns False from 3.13, so a check built
# on it refused a folder it could not enter on one interpreter and passed it
# on the other.
INSIDE, OUTSIDE, UNSEEN = "inside", "outside", "unseen"


def _seen_realpath(path_str: str) -> str | None:
    """`path_str` with every link resolved, or None when a part of it that
    exists cannot be looked at. A part that does not exist (and so every
    part after it) is taken as written: no link can be there. A part that
    exists but leads to nothing (a dangling link) is None: where a write
    through it would land cannot be proven."""
    try:
        path = path_str if os.path.isabs(path_str) else os.path.join(os.getcwd(), path_str)
    except (OSError, ValueError):
        return None
    tail: list[str] = []
    while True:
        try:
            real = os.path.realpath(path, strict=True)
        except (FileNotFoundError, NotADirectoryError):
            try:
                os.lstat(path)
            except (FileNotFoundError, NotADirectoryError):
                parent, name = os.path.split(path)
                if parent == path:
                    return None
                tail.append(name)
                path = parent
                continue
            except (OSError, ValueError):
                return None
            return None
        except (OSError, ValueError, RuntimeError):
            return None
        return os.path.normpath(os.path.join(real, *reversed(tail)))


def _under(path: str, roots: list[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in roots)


def path_place(path_str: str) -> str:
    """INSIDE when `path_str` lands inside an allowed root after its links
    are resolved and this process saw every part of it that exists; UNSEEN
    when it is written inside a root but a part cannot be looked at; else
    OUTSIDE. Only INSIDE passes the check."""
    if not isinstance(path_str, str) or not path_str or "\x00" in path_str:
        return OUTSIDE
    written_roots, seen_roots = [], []
    for root in _allowed_roots():
        written_roots.append(os.path.normpath(os.path.abspath(str(root))))
        seen = _seen_realpath(str(root))
        if seen is not None:
            seen_roots.append(seen)
    real = _seen_realpath(path_str)
    if real is not None:
        return INSIDE if _under(real, seen_roots) else OUTSIDE
    written = os.path.normpath(os.path.abspath(path_str))
    return UNSEEN if _under(written, written_roots + seen_roots) else OUTSIDE


def _within_allowed(path_str: str) -> bool:
    """True only when the mediator can prove the path lands inside an
    allowed root (path_place is INSIDE)."""
    return path_place(path_str) == INSIDE


def path_refusal(flag: str, value: str) -> str | None:
    """The refusal for a file flag's value, else None."""
    place = path_place(value)
    if place == INSIDE:
        return None
    if place == UNSEEN:
        return (f"file path for {flag} ({value!r}) cannot be checked: a folder on the "
                "way cannot be looked into, or a link on it loops or leads nowhere")
    return f"file path for {flag} ({value!r}) is outside ea-bot dirs"


def file_arg_positions(argv: list[str]):
    """Yield (index, flag, value, attached) for every FILE_FLAGS use in argv.

    `index` is the argv slot holding the VALUE, and `attached` says which
    spelling was used, so a caller can rewrite the value in place (the mediator
    does, to redirect the child at a private staging path).

    Handles BOTH argv spellings argparse accepts: ``--body-file /path`` AND
    ``--body-file=/path``. Matching the bare token only would let the ``=``
    form skip path confinement on both sides of the boundary, since the owner-side
    mediator re-runs this same function.
    """
    for i, a in enumerate(argv):
        if a in FILE_FLAGS:
            if i + 1 < len(argv):
                yield i + 1, a, argv[i + 1], False
            continue
        name, sep, value = a.partition("=")
        if sep and name in FILE_FLAGS:
            yield i, name, value, True


def _file_args(argv: list[str]):
    """Yield (flag, value) for every FILE_FLAGS occurrence in argv."""
    for _, flag, value, _attached in file_arg_positions(argv):
        yield flag, value


# Options that name a mail object by id. Graph and Gmail ids use only these
# characters; anything else (a slash, a dot, a percent escape) could name the
# same object through another URL spelling and so escape its draft lock.
ID_FLAGS = {"--message-id", "--draft-id", "--conversation-id", "--event-id",
            "--thread-id", "--reply-to-message-id", "--attachment-id",
            # A Drive file id (drive_client.py); no other mediated tool has --id.
            "--id"}
_ID_RE = re.compile(r"[A-Za-z0-9_=+-]{1,512}")
# Gmail attachment ids run longer than message ids; the characters are the same.
_LONG_ID_RE = re.compile(r"[A-Za-z0-9_=+-]{1,4096}")
_LONG_ID_FLAGS = {"--attachment-id"}


def is_plain_id(value, *, long: bool = False) -> bool:
    """True when `value` is a plain mail id: only the characters Graph and
    Gmail ids use, the mediator's own test for every ID_FLAGS value. An
    owner process that builds a Graph path from an id in resident space
    checks it with this first."""
    return isinstance(value, str) and bool(
        (_LONG_ID_RE if long else _ID_RE).fullmatch(value))


def _id_args(argv: list[str]):
    """Yield (flag, value) for every ID_FLAGS use, either spelling."""
    for i, a in enumerate(argv or []):
        if a in ID_FLAGS:
            if i + 1 < len(argv):
                yield a, str(argv[i + 1])
            continue
        name, sep, value = a.partition("=")
        if sep and name in ID_FLAGS:
            yield name, value


def id_error(argv: list[str], *, allow_empty: bool = False) -> str | None:
    """The refusal for the first ID_FLAGS value in argv that is not a plain
    mail id, else None. `allow_empty` lets an empty value pass (an owner
    caller's "no conversation id")."""
    for flag, value in _id_args(argv):
        if allow_empty and value == "":
            continue
        if not is_plain_id(value, long=flag in _LONG_ID_FLAGS):
            return f"{flag} ({value!r}) is not a plain mail id"
    return None


# Verbs whose --message-id names a token's subject, not a mail object.
_NOT_ID_VERBS = {("graph_actions", "request-confirm")}


def refuse_unplain_ids(tool: str, verb: str, argv: list[str]) -> None:
    """Call right after parse_args() in a mail tool. Exit 2 when an id
    option holds anything but a plain mail id (or nothing). The mediator
    checks the resident's requests; this holds an owner process that runs
    the tool directly (the bot, the remote briefing, a cron) with an id it
    read in resident space to the same test."""
    if (tool, verb) in _NOT_ID_VERBS:
        return
    err = id_error(argv, allow_empty=True)
    if err:
        _refuse(f"refused: {err}")


def sanitize(tool: str, verb: str, argv: list[str]) -> str | None:
    """Return an error string if the request is unsafe, else None.

    Enforced on BOTH sides: the ea-bot shim (fail fast) and the owner-side service
    (the real boundary, which never trusts the client). Option spellings are
    checked first, since path confinement matches file flags by exact
    spelling."""
    if tool == PLUGIN_RUN_TOOL:
        return plugin_run_error(verb, argv)
    err = option_error(tool, verb, argv)
    if err:
        return err
    if is_resident_net(tool, verb):
        # The child is the resident: it opens only what the resident may,
        # and each listed verb confines its own writes (RESIDENT_NET).
        return None
    for flag, value in _file_args(argv):
        err = path_refusal(flag, value)
        if err:
            return err
    return id_error(argv)


def plugin_run_error(verb: str, argv: list[str]) -> str | None:
    """The shape of a plugin script run: `run <absolute script.py> [args]`.
    Whether the script may run is the mediator's decision, from the plugin
    tool grants and the deny list an owner process reads
    (plugin_registry.script_call_error)."""
    if verb != PLUGIN_RUN_VERB or not argv or argv[0] != PLUGIN_RUN_VERB:
        return f"a plugin script run is the verb {PLUGIN_RUN_VERB!r}"
    if len(argv) < 2 or not all(isinstance(a, str) for a in argv):
        return "name the plugin script to run"
    script = argv[1]
    if (not script.startswith("/") or not script.endswith(".py")
            or ".." in script.split("/") or "\x00" in "".join(argv)):
        return f"{script!r} is not an absolute path of a .py script"
    return None


def cwd_error(cwd) -> str | None:
    """The refusal for the working directory a resident-net request names,
    else None. The mediator's child changes to it as the resident."""
    if cwd in (None, ""):
        return None
    if (not isinstance(cwd, str) or not cwd.startswith("/") or len(cwd) > 1024
            or ".." in cwd.split("/") or "\x00" in cwd or "\n" in cwd):
        return "the working directory is not a plain absolute path"
    return None


def _refuse(msg: str, code: int = 2):
    print(json.dumps({"status": "error", "message": msg}), file=sys.stderr)
    sys.exit(code)


def forward_or_none(tool: str, argv: list[str], transform=None):
    """Call as the first line of a client's main(). Never returns when it
    mediates; returns None to let the client run directly. `transform`
    rewrites the mediator's stdout before it is printed (the id handles
    a run's reads get)."""
    if not should_mediate():
        return None
    verb = argv[0] if argv else ""
    autohold = is_ea_managed_autohold(tool, verb, argv)
    if is_gated(tool, verb) and not autohold:
        _refuse(f"BLOCKED: '{verb}' sends or mutates externally and runs only "
                f"owner-side after a button in the chat. Create the draft/event and the "
                f"bot will post the confirmation.")
    if not (is_safe(tool, verb) or autohold):
        _refuse(f"unknown or unmediated verb '{tool} {verb}'")
    err = sanitize(tool, verb, argv)
    if err:
        _refuse(f"BLOCKED: {err}")
    _answer(_request(tool, verb, argv), transform)


def _request(tool: str, verb: str, argv: list[str], *, wait_s: float = TIMEOUT_S,
             extra: dict | None = None) -> dict | None:
    """Queue one checked request and wait for the mediator's answer:
    {"stdout", "stderr", "rc"}, or None when none came in `wait_s`. Only
    the resident queues one; its callers have asked should_mediate."""
    if not should_mediate():
        return None
    QUEUE.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(QUEUE, 0o2770)  # group-writable so the owner-side mediator can reply
    except OSError:
        pass
    rid = f"{int(time.time() * 1000)}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    req = QUEUE / f"req-{rid}.json"
    resp = QUEUE / f"resp-{rid}.json"
    tmp = QUEUE / f".req-{rid}.tmp"
    body = {"tool": tool, "verb": verb, "argv": list(argv),
            "ts": time.time(),
            # Dispatch identity for the draft-events journal.
            # The mediator's child runs as the owner with a fresh
            # env, so the run id must ride in the request or
            # every mediated record is unlabelled.
            "run_id": os.environ.get("EA_RUN_ID", ""),
            # The model of the turn (EA_TURN_MODEL), for the
            # release log's counts by model. Data only: the
            # resident writes it, so nothing gates on it.
            "model": os.environ.get("EA_TURN_MODEL", "")[:40],
            # The Graph breaker lane of the caller (a cron
            # lane sets background); none is the owner's own.
            "lane": os.environ.get(GRAPH_LANE_ENV, ""),
            # The proof of a run the owner's side started with no
            # chat turn (owner_runs.ENV). The mediator checks it.
            OWNER_RUN_FIELD: os.environ.get("EA_OWNER_RUN", "")[:64]}
    body.update(extra or {})
    tmp.write_text(json.dumps(body))
    try:
        os.chmod(tmp, 0o640)
    except OSError:
        pass
    os.replace(tmp, req)

    deadline = time.time() + wait_s
    while time.time() < deadline:
        if resp.exists():
            try:
                r = json.loads(resp.read_text())
            except Exception:
                time.sleep(POLL_S)
                continue
            try:
                resp.unlink()
            except OSError:
                pass
            return r if isinstance(r, dict) else {}
        time.sleep(POLL_S)
    return None


def _answer(r: dict | None, transform=None):
    """Print the mediator's answer as the tool's own and exit with its code."""
    if r is None:
        _refuse("mail mediator did not respond in time "
                "(is ea-mail-mediator.service running?)", code=3)
    out = r.get("stdout", "")
    if transform is not None and int(r.get("rc", 0)) == 0:
        try:
            out = transform(out)
        except Exception:
            pass
    sys.stdout.write(out)
    sys.stderr.write(r.get("stderr", ""))
    sys.exit(int(r.get("rc", 0)))


def in_net_sandbox() -> bool:
    """True in a command of a Codex turn whose sandbox has no network, and
    never in the resident child the mediator starts for such a turn."""
    return (os.environ.get(SANDBOX_ENV) == "1"
            and os.environ.get(RESIDENT_DIRECT_ENV) != "1")


def _is_ghost_run() -> bool:
    return os.environ.get("EA_RUN_ID", "").startswith(GHOST_RUN_PREFIX)


def resident_net_applies(tool: str, verb: str) -> bool:
    """True when this process should hand `tool verb` to the mediator to run
    as the resident with the network: a Codex turn's sandbox, a mediated
    host, a RESIDENT_NET verb, and for a ghost run a read only."""
    if not in_net_sandbox() or not is_resident_net(tool, verb):
        return False
    if _is_ghost_run() and (tool, verb) not in GHOST_RESIDENT_NET:
        return False
    return should_mediate()


def sandbox_request(tool: str, argv: list[str]) -> dict | None:
    """Run one resident-net call through the mediator and return its answer
    ({"stdout", "stderr", "rc"}) to the caller. None when the call does not
    forward (resident_net_applies); a refusal or a silent mediator comes
    back as an answer with a nonzero rc."""
    verb = argv[0] if argv else ""
    if not resident_net_applies(tool, verb):
        return None
    err = sanitize(tool, verb, argv)
    if err:
        return {"stdout": "", "rc": 2,
                "stderr": json.dumps({"status": "error", "message": f"BLOCKED: {err}"})}
    limit = PLUGIN_RUN_TIMEOUT_S if tool == PLUGIN_RUN_TOOL else RESIDENT_NET_TIMEOUT_S
    r = _request(tool, verb, argv, wait_s=limit + RESIDENT_WAIT_MARGIN_S,
                 extra={"cwd": os.getcwd()})
    if r is None:
        return {"stdout": "", "rc": 3, "stderr": json.dumps({"status": "error", "message": (
            "mail mediator did not respond in time "
            "(is ea-mail-mediator.service running?)")})}
    return r


def sandbox_forward(tool: str, argv: list[str]):
    """Call first in the main() of a RESIDENT_NET tool, before any import
    the sandbox may lack. In a Codex turn's sandbox on a mediated host it
    runs the call through the mediator (as the resident, outside the
    sandbox), prints the answer and exits. Everywhere else it returns None
    and the tool runs here: a Claude turn, the owner, the mediator's own
    child, a host with no mediator."""
    r = sandbox_request(tool, argv)
    if r is not None:
        _answer(r)
    return None
