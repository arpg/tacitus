#!/usr/bin/env python3
"""Zero-token notifier for cron agents, plugins and the preprocessor.

post() holds the quiet-hours gate and the SPLIT_MARKER split, then
routes by the configured chat frontend (`chat.frontend` in
ea-config.json):

  * slack: one incoming-webhook POST per part, the same payloads
    chat_alerts always sent. Webhook URLs come from
    slack_webhooks.json in the private dir; only a process that is not
    the owner's falls back to ~/.ea/config. A webhook returns no message
    id, so beside a web chat shadow the post is not mirrored into it.
    Beside a web chat shadow, a post to the EA channel (`ea-assistant`,
    no blocks) goes through the composite instead, with the bot's token,
    so the web chat gets a copy (_send_through_shadow).
  * web: the parts go into the web chat's store as the bot, all in one
    new thread, through the writer-only web front end
    (chat.load_frontend(for_cli=True)); the bot's tail thread pushes
    them to the open streams. The channel is the one
    `chat.web.notify[<channel_key>].channel` names, else the EA channel
    (Scheduling for the `scheduling` key while the store holds it).
    A digest key (DIGEST_KEYS) always goes to the digest channel, which
    is made when it is missing. Only an owner process writes the store,
    which is the owner's; any other process posts nothing and says so.
  * memory: parts are recorded in MEMORY_POSTS (tests).

post_digest() posts a mail digest where no Claude lane reads it: the
digest channel on the web chat, the `mail-digest` webhook on Slack
(Mail digests, below).

On the web chat, post() and post_digest() return the key of the thread
the post opened (a non-empty str) where they would return True, so a
caller can link to it (usage_tips: the push of a weekly tip opens its
thread).

Debug mode (the chat block's `diagnostics`, off by default;
diagnostics_on) is the one gate for the bot's own checks and reports. A
caller marks such a post `diagnostic=True` (post, post_digest,
chat_alerts.post_to_chat). With debug mode off it goes to no
frontend and to no quiet-hours queue: the call prints one line and
returns True, so the caller's cursor moves on as after a post. A post
with no mark (an alert: a service down, a sign-in that broke, a boundary
check that fails) goes out either way. On the web chat the health
channel leaves the app while debug mode is off (botcore's
WebFrontend.hidden_channels), so a health post that still goes out goes
to the status light (below), and to the EA channel only when the light
is not running (_web_route). A poster whose report is the only use of
its work asks diagnostic_muted() first and builds nothing while debug
mode is off. docs/webchat.md, Debug mode, lists each poster and its kind.

The status light (preprocessor/status_light.py, docs/webchat.md, Status
light) carries the system's own alerts and reports on the web chat, in
any mode: none is a post in a conversation. A poster names its alert
(`light=`, one of LIGHT_KINDS) and post() then hands it to the light: a
state kind (the sentinel, the boundary audit, a plugin's integrity) is
read by the light from the poster's own record, so nothing is stored here;
a notice kind (the sealed-mail tripwire, the persistence watch, an
outbound review, a rule that changed) is kept in the web chat's store with
its full text until the owner marks it read; an event kind (an eval
report, the nightly reconcile, the housekeeping) is kept as a history
entry. A scheduled run's status line (`notice="run:<job>"`) is an event
too, and an alert under the health key that names no kind is a notice to
read while the health room is hidden. In debug mode each one also goes to
the health room as it was written: the room is the log. A diagnostic
report (an event kind posted with `diagnostic=True`) goes to that room
alone, where it has one, so the light's history holds no second copy of
it beside the warnings. Only while the bot's light runs (its tick within
LIGHT_ALIVE_S); otherwise, and on any failure, the alert posts as before.
Slack keeps every post.

Home (docs/webchat.md, Home) carries the morning briefing and the
afternoon update on the web chat: run-agent.sh names the report
(`home=<agent>`, one of HOME_KINDS) and post() then keeps its text in the
web chat's store for Home. With the web block's `home.briefing` "both"
(the default) the report also posts in the EA channel, whose push says it
is there; with "home" Home alone has it and one short push opens Home;
"post" keeps only the post. Only on the web chat alone (Slack and a
shadow keep the post), and while the bot's Home ticked within
HOME_ALIVE_S; otherwise, and on any failure, it posts as before. The call
returns True either way, so the briefing's marker for the sentinel is
written as after a post.

post_as_bot() is the direct post with bot credentials that owner-side
jobs (scheduled_sends, owner plugins) use for alerts into the EA
channel. llm_tool_grants() names the chat tools the LLM gets on the
configured platform, without building a client.

CLI:
    chat_notify.py llm-grants
    chat_notify.py post --key personal --text "..." [--diagnostic] [--light <kind>] [--home <agent>]
    chat_notify.py debug [on|off]     # debug mode: say it, or set it (owner only)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

try:
    import owner_trust as _ot
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import owner_trust as _ot
    from preprocessor import release_packages  # noqa: F401
import requests

EA_DIR = _ot.ea_dir()
WEBHOOKS_FILE = EA_DIR / "config" / "slack_webhooks.json"

# Multi-post split marker. When this string appears in the text passed
# to post(), the text is split on the marker and each part is posted as
# its own top-level message (earlier parts land higher in scrollback).
# Skills that already emit the literal value keep working, so it must not
# be renamed.
SPLIT_MARKER = "---===FF_BRIEFING_SPLIT===---"

SLACK_POST_URL = "https://slack.com/api/chat.postMessage"
SLACK_LLM_GRANTS = ("mcp__claude_ai_Slack__slack_read_channel,"
                    "mcp__claude_ai_Slack__slack_read_thread,"
                    "mcp__claude_ai_Slack__slack_read_user_profile")

# What the memory frontend "sent": (channel_key, text, blocks) tuples.
MEMORY_POSTS: list[tuple] = []


def _chat_pkg():
    try:
        import chat
    except ImportError:
        from preprocessor import chat
    return chat


def _ea_config():
    try:
        import ea_config
    except ImportError:
        from preprocessor import ea_config
    return ea_config


def _chat_cfg() -> dict:
    return _ea_config().get_chat()


def frontend_name() -> str:
    """The configured chat frontend ("slack" when unset)."""
    return str(_chat_cfg().get("frontend") or "slack")


def card_place() -> str:
    """Where every card with buttons waits, as a sentence names it ("is in
    ..."): the configured front end's `card_place` prompt string, "your
    DM" on Slack and "your list on Home" on the web chat, so one source names
    the place for the bot, the prompts and the posters."""
    try:
        try:
            from chat import prompt_strings_for_config
        except ImportError:
            from preprocessor.chat import prompt_strings_for_config
        return str(prompt_strings_for_config().get("card_place") or "your DM")
    except Exception:
        return "your DM"


# The key the health and boundary checks post under (health_channel_key).
HEALTH_KEY = "health"


def diagnostics_on() -> bool:
    """True while debug mode is on: the chat block's `diagnostics` is a
    literal true (ea_config.diagnostics_on). Off by default, on a fresh
    install and on one whose block predates the switch."""
    return _ea_config().diagnostics_on(_chat_cfg())


def _withheld(channel_key: str, text: str) -> bool:
    """A diagnostic left out while debug mode is off: one line in this
    process's output (the owner's cron log), with no text of the post,
    which can carry mail. True, as a post that went out."""
    print(f"[debug mode off] diagnostic for '{channel_key}' not posted "
          f"({len(text)} characters); Settings > Debug mode posts these")
    return True


def diagnostic_muted(channel_key: str, what: str = "report") -> bool:
    """True while a diagnostic for `channel_key` would not go out (debug
    mode off). A poster asks before it builds the report and skips the
    build, so no work goes into a post nobody reads; one line in its log
    says so. A fault the owner must see goes to the status light instead
    (scheduled_runs.py, a `light=` kind), never through this gate."""
    if diagnostics_on():
        return False
    print(f"[debug mode off] {what} for '{channel_key}' not built; Settings > Debug mode posts these")
    return True


def _owner_trust():
    try:
        import owner_trust
    except ImportError:
        from preprocessor import owner_trust
    return owner_trust


def _secret(name: str) -> str:
    """A credential by the owner_trust rule: the environment, then the
    owner-private secrets.env, then EA_DIR/.env.secrets if it passes the
    ownership checks; "" when none has it. ~/.ea/.env is never read for
    a secret: the resident can write it."""
    ot = _owner_trust()
    return ot.owner_secret(name, legacy=EA_DIR / ot.LEGACY_SECRETS_FILE)


# ── Slack webhooks ────────────────────────────────────────────────────

def _webhooks_path() -> Path:
    """The webhook file this process reads. An owner process
    (owner_trust.is_owner_process) reads only the copy in the owner-private
    directory: the copy in ~/.ea/config is ea-bot space, and a URL there
    would carry the owner's posts wherever ea-bot points it. Any other
    process takes the private copy when it can see it, else the config copy."""
    ot = _owner_trust()
    private = ot.private_dir() / "slack_webhooks.json"
    if ot.is_owner_process():
        return private
    for p in (private, WEBHOOKS_FILE):
        try:
            if p.exists():
                return p
        except OSError:
            continue
    return WEBHOOKS_FILE


def _load_webhooks() -> dict:
    """{channel key: webhook URL}. An owner process reads the private copy
    with the owner checks (owner_trust.read_owner_file: owned by this user,
    not a link, not writable by others); a copy that fails them gives {}
    with a warning."""
    path = _webhooks_path()
    ot = _owner_trust()
    try:
        if ot.is_owner_process():
            data = json.loads(ot.read_owner_file(path))
        elif path.exists():
            data = json.loads(path.read_text())
        else:
            return {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, ot.OwnerTrustError) as e:
        print(f"WARNING: webhook file {path} refused: {e}", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def _send_slack(channel_key: str, parts: list[str], blocks: Optional[list]) -> bool:
    if channel_key == "ea-assistant" and not blocks:
        mirrored = _send_through_shadow(parts)
        if mirrored is not None:
            return mirrored
    webhooks = _load_webhooks()
    url = webhooks.get(channel_key)
    if not url:
        print(f"WARNING: No webhook configured for '{channel_key}'")
        print(f"  Configure in {_webhooks_path()}")
        print(f"  Message was: {(parts[0] if parts else '')[:100]}...")
        return False

    all_ok = True
    for i, part in enumerate(parts):
        payload = {"text": part}
        # Attach `blocks` only to the LAST part (typical caller pattern:
        # blocks accompany the main briefing, not auxiliary posts).
        if blocks and i == len(parts) - 1:
            payload["blocks"] = blocks
        try:
            resp = requests.post(url, json=payload)
        except requests.RequestException as e:
            print(f"Slack post failed (network error): {e}")
            all_ok = False
            continue
        if resp.status_code != 200:
            print(f"Slack post failed ({resp.status_code}): {resp.text}")
            all_ok = False
    return all_ok


LAST_EA_POST = "last-ea-post.json"


def _note_ea_post(ref) -> None:
    """Record where this EA-channel post went ({channel, ts, at, run_start},
    owner private): the bot's event sweeper threads the cards a scheduled
    run staged under the post that run made, not at the channel's top
    level. `run_start` is the start run-agent.sh exports for its run
    (EA_SCHEDULED_RUN_START); 0 for a post no run made, whose record
    threads no card."""
    try:
        import time
        try:
            start = float(os.environ.get("EA_SCHEDULED_RUN_START") or 0)
        except ValueError:
            start = 0.0
        path = _owner_trust().private_dir() / LAST_EA_POST
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"channel": ref.channel, "ts": ref.id,
                                   "at": time.time(), "run_start": start}))
        os.replace(tmp, path)
    except Exception as e:
        print(f"WARNING: the post's place was not recorded ({e}); its cards post at the top level")


def _send_through_shadow(parts: list[str]) -> bool | None:
    """Beside a web chat shadow, the parts through the composite into the
    EA channel: the same posts on Slack, made with the bot's token, each
    copied into the web chat under Slack's id. None when no shadow is
    named, or the composite cannot be built or refuses the first part: the
    caller then posts through the webhook. Once a part is out, a later
    failure is False."""
    if _chat_cfg().get("shadow") != "web" or not parts:
        return None
    try:
        fe = _room_frontend()
        channel = getattr(fe, "main_channel", "")
        if getattr(fe, "shadow", None) is None or not channel:
            return None
        ref = fe.post(channel, parts[0])
    except Exception as e:
        print(f"WARNING: no web chat copy of this post ({e}); posting to Slack alone")
        return None
    _note_ea_post(ref)
    ok = True
    for part in parts[1:]:
        try:
            fe.post(channel, part)
        except Exception as e:
            print(f"Slack post failed: {e}")
            ok = False
    return ok


# ── The web chat's origin note ────────────────────────────────────────

def _note_origin(fe, channel: str, thread_key: str, channel_key: str) -> None:
    """Record in the web chat's store that this notifier post opened the
    thread, under its channel key: the thread-state rules take such a
    thread as an automated post (docs/webchat-state.md, rule 7). `fe` is
    the web front end, or a composite whose shadow is one. Best effort: a
    failure leaves the post as it is."""
    for web in (fe, getattr(fe, "shadow", None)):
        note = getattr(getattr(web, "store", None), "note_origin", None) if web is not None else None
        if callable(note):
            try:
                note(channel, thread_key, channel_key)
            except Exception as e:
                print(f"Web chat origin note failed: {e}")
            return


# ── Project rooms ─────────────────────────────────────────────────────
# A room is addressed by its channel id, on every frontend, through the
# chat abstraction (chat.load_frontend): `post(channel, text)` with no
# thread opens a new top-level post. The owner's own record (owner_rooms)
# is the authority on which rooms exist; the registry in ea-bot space is
# never consulted here, and a process that cannot read the owner record
# posts nowhere.

ROOM_KEY_PREFIX = "room:"
_ROOM_FE: list = []


def room_key(channel_id: str) -> str:
    """The channel key that posts to one project room (a new thread)."""
    return ROOM_KEY_PREFIX + str(channel_id)


def _owner_room(channel_id: str) -> dict | None:
    """The owner record's row for a room the bot may post in, or None."""
    try:
        try:
            import owner_rooms
        except ImportError:
            from preprocessor import owner_rooms
        row = owner_rooms.get(channel_id)
    except Exception:
        return None
    if not row or row.get("archived_by_bot"):
        return None
    return row


def _room_frontend():
    """One sender-only frontend per process, for the room posts."""
    if not _ROOM_FE:
        _ROOM_FE.append(_chat_pkg().load_frontend(for_cli=True))
    return _ROOM_FE[0]


def room_mention(channel_id: str) -> str:
    """The room as a link in the frontend's own syntax; `#<name>` from
    the owner record when the frontend cannot say."""
    row = _owner_room(channel_id) or {}
    try:
        return _room_frontend().mention(channel_id)
    except Exception:
        return f"#{row.get('name') or channel_id}"


# ── The web chat alone ────────────────────────────────────────────────
# With `"frontend": "web"` the store is the chat: a post goes into it as
# the bot, and the bot's tail thread pushes it to the open streams
# (docs/webchat.md, CLI senders). The `web.notify` map takes the
# notifier's channel keys, each naming a web channel id
# ({"ea-assistant": {"channel": "main"}}); a key it does not name goes to
# the EA channel, and `scheduling` to the Scheduling channel while the
# store holds it. A digest key goes to the digest channel whatever the
# map says: the briefing's chat reader reads the EA channel, and a
# channel of kind `digest` never.

WEB_DIGEST_ID = "digests"
WEB_DIGEST_NAME = "Mail digests"
WEB_DIGEST_KIND = "digest"
WEB_DIGEST_ABOUT = "Mail digests written by the remote model. Claude does not read this channel."


def _web_cfg() -> dict:
    web = _chat_cfg().get("web")
    return web if isinstance(web, dict) else {}


def _web_target(channel_key: str) -> str:
    """The web channel `web.notify[<channel_key>]` names, or ""."""
    notify = _web_cfg().get("notify")
    entry = notify.get(channel_key) if isinstance(notify, dict) else None
    return str(entry.get("channel") or "") if isinstance(entry, dict) else ""


def _web_sender():
    """The writer-only web front end on the owner's store, or None (with
    the reason printed) in a process that is not the owner's: the copy such
    a process could open is one the bot never reads."""
    if not _owner_trust().is_owner_process():
        print("WARNING: the web chat's store is the owner's and this process is not; "
              "nothing posted (docs/webchat.md, CLI senders)")
        return None
    fe = _room_frontend()
    fe.start()
    return fe


def _web_channel(fe, cid: str) -> bool:
    """True when the store holds channel `cid`. The EA channel, the DM and
    the digest channel are made here when the bot has not made them yet."""
    if fe.store.channel(cid) is not None:
        return True
    dm = fe.dm_channel(fe.owner_id)
    own = {fe.main_channel: (getattr(fe, "main_channel_name", "") or fe.main_channel, "main"),
           dm: (dm, "dm"),
           WEB_DIGEST_ID: (WEB_DIGEST_NAME, WEB_DIGEST_KIND, False, WEB_DIGEST_ABOUT)}
    if cid not in own:
        return False
    fe.store.upsert_channel(cid, *own[cid])
    return True


def _web_sched(fe) -> str:
    """The web chat's Scheduling channel while the store holds it and it
    is not archived (the bot archives it when the web block turns it
    off), else ""."""
    cid = str(getattr(fe, "sched_channel", "") or "")
    row = fe.store.channel(cid) if cid else None
    return cid if row and row.get("kind") == "sched" and not row.get("archived") else ""


def _web_route(fe, channel_key: str, direct: bool = False) -> str:
    """The web channel a key posts to: the one `web.notify` names, else
    the DM for a direct message, Scheduling for the `scheduling` key while
    that channel is there, and the EA channel for the rest. A digest key
    never comes here (_send_digest names its channel). While debug mode is
    off, the health channel is out of the drawer (when it is a room,
    WebFrontend.diagnostic_channels), so what still posts under the health
    key, an alert, goes to the EA channel."""
    target = _web_target(channel_key)
    if target and channel_key == HEALTH_KEY and not diagnostics_on():
        hidden = getattr(fe, "diagnostic_channels", None)
        if callable(hidden) and target in hidden():
            return fe.main_channel
    if target:
        return target
    if direct:
        return fe.dm_channel(fe.owner_id)
    if channel_key == "scheduling":
        return _web_sched(fe) or fe.main_channel
    return fe.main_channel


def _note_notice(channel: str, thread: str, notice: str, conversation_id: str = "",
                 message_id: str = "") -> None:
    """Record a system notice the web chat now shows (system_notices), so it
    stops counting as unread once it is settled. Never raises."""
    try:
        try:
            import system_notices
        except ImportError:
            from preprocessor import system_notices
        system_notices.record(channel, thread, notice, conversation_id=conversation_id,
                              message_id=message_id)
    except Exception as e:
        print(f"[notices] the {notice} notice was not recorded ({type(e).__name__})")


def _send_web(channel_key: str, parts: list[str], *, channel: str = "",
              direct: bool = False, thread: str = "", notice: str = "",
              about: tuple[str, str] = ("", "")) -> bool | str:
    """Post the parts in one new thread, or into `thread` when given: in
    `channel` when given, else where _web_route sends the key. The
    thread's key, False on a failure. `notice` names a system notice, kept
    with the mail it is `about` (conversation and message ids)."""
    try:
        fe = _web_sender()
        if fe is None:
            return False
        cid = channel or _web_route(fe, channel_key, direct)
        if not _web_channel(fe, cid):
            print(f"WARNING: web chat channel {cid!r} (for '{channel_key}') does not exist; "
                  "nothing posted")
            return False
        # The key goes with the post, so the push policy reads the thread's
        # origin when it decides (a briefing pushes; another notice does not).
        first = fe.post(cid, parts[0], thread_ts=thread) if thread else \
            fe.post(cid, parts[0], origin=channel_key)
        key = thread or first.thread_key
        for part in parts[1:]:
            fe.post(cid, part, thread_ts=key)
        if notice and key:
            _note_notice(cid, key, notice, *about)
        return key or True
    except Exception as e:
        print(f"Web chat post failed: {e}")
        return False


def _send_item(channel_key: str, parts: list[str], conversation_id: str,
               message_id: str, notice: str = "") -> bool | str:
    """A post about one mail conversation on the web chat (item_threads):
    into the thread that conversation already has where the key posts,
    nothing when that thread carries this message already, else a new
    thread, recorded as the conversation's."""
    try:
        import item_threads
    except ImportError:
        from preprocessor import item_threads
    known = item_threads.find(conversation_id)
    if known and message_id and message_id in known["messages"]:
        print("[item-threads] its thread already carries this message; nothing posted")
        return True
    fe = _web_sender()
    if fe is None:
        return False
    cid = _web_route(fe, channel_key)
    thread = known["thread"] if known and known["channel"] == cid else ""
    key = _send_web(channel_key, parts, channel=cid, thread=thread, notice=notice,
                    about=(conversation_id, message_id))
    if isinstance(key, str) and key:
        try:
            item_threads.record(conversation_id, cid, key, [message_id])
        except Exception as e:
            print(f"[item-threads] thread not recorded: {e}")
    return key


def _send_room(channel_key: str, parts: list[str]) -> bool | str:
    cid = channel_key[len(ROOM_KEY_PREFIX):]
    if _owner_room(cid) is None:
        print(f"WARNING: '{channel_key}' is not a room in the owner's record; nothing posted")
        return False
    try:
        fe = _room_frontend()
        first = fe.post(cid, parts[0])
        _note_origin(fe, cid, getattr(first, "thread_key", ""), channel_key)
        for part in parts[1:]:
            fe.post(cid, part, thread_ts=first.thread_key)
        return (first.thread_key or True) if frontend_name() == "web" else True
    except Exception as e:
        print(f"Room post to {cid} failed: {e}")
        return False


# ── Mail digests ──────────────────────────────────────────────────────
# A digest carries what the remote model read for the owner alone: the
# mail the gate leaves out of the Claude lanes (mail_gate digest), the
# list and admissions digests (remote_digests) and the briefing preview
# (remote_briefing --preview). It goes where no Claude lane reads: the
# digest channel on the web chat, the `mail-digest` webhook on Slack. A digest key never waits in the
# quiet-hours queue, which sits in the resident's space.

DIGEST_STREAM = "mail-digest"
DIGEST_KEYS = ("mail-digest", "list-digest", "admissions-digest", "briefing-preview")


def _send_digest(key: str, parts: list[str]) -> bool | str | None:
    """The parts of one digest in one thread at the digest place; None
    when the frontend has none (post_digest)."""
    name = frontend_name()
    if name == "web":
        return _send_web(key, parts, channel=WEB_DIGEST_ID)
    if name == "slack":
        if not _load_webhooks().get(DIGEST_STREAM):
            return None
        return _send_slack(DIGEST_STREAM, parts, None)
    if name == "memory":
        MEMORY_POSTS.extend((key, part, None) for part in parts)
        return True
    return None


def post_digest(key: str, text: str, *, diagnostic: bool = False) -> bool | str | None:
    """Post one digest. `key` names it (DIGEST_KEYS; the web chat records
    it as the thread's notifier key). Web chat: a new thread in the digest
    channel, made when it is missing. Slack: the `mail-digest`
    webhook. True when it posted (the thread's key on the web chat), False
    when the post failed, None when the frontend has no such place (Slack
    without that webhook, or no chat): the caller decides, and nothing
    goes to a channel a Claude lane reads. post() routes a digest key here
    too. A `diagnostic` digest (the mail held back, a briefing preview)
    posts only in debug mode; with it off the call returns True."""
    if diagnostic and not diagnostics_on():
        return _withheld(key, text)
    return _send_digest(key, [text])


def web_direct(text: str) -> bool:
    """A direct message on the web chat alone (chat.direct.send_direct):
    a new thread in the DM, or in the channel `web.notify` names for
    `personal`."""
    return bool(_send_web("personal", [text], direct=True))


# ── The status light ─────────────────────────────────────────────────
# The alerts and reports the web chat's status light carries, in any mode.
# A state kind: the light reads the poster's own record, so the post is
# left out. A notice kind: kept in the store until the owner marks it read
# (the security alerts he must see; docs/security-model.md). An event kind: kept
# as a history entry, read as it comes (`event:<kind>` in the store).

LIGHT_STATE_KINDS = ("sentinel", "boundary", "plugin-integrity")
LIGHT_NOTICE_KINDS = ("tripwire", "persistence", "outbound", "outbound-check", "preferences")
LIGHT_EVENT_KINDS = ("eval", "eval-flake", "could-not-run", "release-tests", "reconcile", "closure-signals",
                     "remote-report", "remote-warning", "invite-eval", "housekeeping", "tidy")
LIGHT_KINDS = LIGHT_STATE_KINDS + LIGHT_NOTICE_KINDS + LIGHT_EVENT_KINDS
# The notice an alert under the health key that names no kind becomes
# while the health room is hidden (status_light.GENERIC_NOTICE's words).
LIGHT_UNNAMED = "report"
# The light runs when the bot's tick marked the store within this long.
LIGHT_ALIVE_S = 300
# The longest notice text kept; a report past it is cut with a mark.
LIGHT_NOTICE_MAX = 20_000


def light_carries(kind: str) -> bool:
    """True when an alert of `kind` goes to the status light instead of a
    post: the web chat, in any mode, and a kind the light knows (or a
    scheduled run's `run:<job>`)."""
    return (kind in LIGHT_KINDS or kind.startswith("run:")) and frontend_name() == "web"


def _light(kind: str, text: str) -> bool:
    """Hand an alert to the status light: a notice or an event is stored
    for it, a state kind needs nothing stored. False when the light cannot
    take it (no light running, a process that is not the owner's, a store
    that does not open), and the caller then posts it: no alert is dropped."""
    try:
        fe = _web_sender()
        store = getattr(fe, "store", None)
        if store is None:
            return False
        if not store.light_alive(LIGHT_ALIVE_S):
            print(f"[status light] not running; the {kind} alert posts")
            return False
        body = text if len(text) <= LIGHT_NOTICE_MAX else text[:LIGHT_NOTICE_MAX] + "\n[cut]"
        if kind in LIGHT_NOTICE_KINDS or kind == LIGHT_UNNAMED:
            store.light_notice_add(kind, body)
        elif kind not in LIGHT_STATE_KINDS:
            store.light_notice_add(f"event:{kind}", body, read=True)
        print(f"[status light] {kind} alert shown on the status light, not posted "
              f"({len(text)} characters)")
        return True
    except Exception as e:
        print(f"[status light] the {kind} alert could not go to the light ({e}); it posts")
        return False


def _health_log(text: str) -> bool:
    """In debug mode, an alert the light carries also goes to the health
    room as it was written: the room is the log (docs/webchat.md, Debug
    mode). Nothing while debug mode is off, or where the health key names
    no room of its own (the EA channel named for it gets no system post).
    True when the room took it."""
    target = _web_target(HEALTH_KEY)
    if not diagnostics_on() or not target:
        return False
    try:
        fe = _web_sender()
        rooms = fe.diagnostic_channels() if fe is not None else set()
    except Exception:
        return False
    if target in rooms:
        parts = [p.strip() for p in text.split(SPLIT_MARKER) if p.strip()] or [text]
        return bool(_send_web(HEALTH_KEY, parts, channel=target))
    return False


def _health_hidden() -> bool:
    """True while the web chat's health room is out of the app (debug mode
    off): an alert under the health key that names no kind then goes to
    the light, never to the EA channel."""
    return frontend_name() == "web" and bool(_web_target(HEALTH_KEY)) and not diagnostics_on()


# ── Home ──────────────────────────────────────────────────────────────
# The reports Home carries on the web chat in place of a post, and how
# recently the bot's Home must have ticked for it to take one.

HOME_KINDS = ("morning-briefing", "afternoon-catchup")
HOME_ALIVE_S = 300
# The longest report text kept; a report past it is cut with a mark.
HOME_REPORT_MAX = 40_000
# The push that tells the owner Home has the report: its title and line.
HOME_PUSH = {"morning-briefing": ("Your morning is ready", "Tap to see your day."),
             "afternoon-catchup": ("Your afternoon update is ready", "Tap to see what is left today.")}
HOME_TAG = "home"


def home_place(kind: str) -> str:
    """Where a report of `kind` goes on the web chat alone: "both" (it posts
    and Home keeps a copy, the default), "home" (Home alone) or "" (it only
    posts: another kind, another front end, or `home.briefing` "post")."""
    if kind not in HOME_KINDS or frontend_name() != "web":
        return ""
    home = _web_cfg().get("home")
    place = home.get("briefing") if isinstance(home, dict) else None
    return "" if place == "post" else "home" if place == "home" else "both"


def home_carries(kind: str) -> bool:
    """True when a report of `kind` goes to Home instead of a post."""
    return home_place(kind) == "home"


def _home(kind: str, text: str, push: bool = True) -> bool:
    """Hand a report to Home: its text kept in the store, a `home` event for
    the open apps, and with `push` one push that opens Home (the Briefings
    switch and quiet hours apply, as to the post's own push; a report that
    also posts takes the post's push instead). Home keeps the text alone:
    Today lists the ranking and the ledger, never the post's own list.
    False when Home cannot take it (no Home running, a process that is not
    the owner's, a store that does not open), and the caller then posts it:
    no report is lost."""
    try:
        fe = _web_sender()
        store = getattr(fe, "store", None)
        if store is None:
            return False
        if not store.home_alive(HOME_ALIVE_S):
            print(f"[home] not running; the {kind} posts")
            return False
        if SPLIT_MARKER in text:
            text = "\n\n".join(p.strip() for p in text.split(SPLIT_MARKER) if p.strip())
        body = text if len(text) <= HOME_REPORT_MAX else text[:HOME_REPORT_MAX] + "\n[cut]"
        # as a post would show: Slack marks become Markdown
        store.home_report(kind, fe._out(body))
        store.home_emit({"report": kind})
        if push:
            _home_push(fe, kind)
        print(f"[home] the {kind} is on Home{'' if push else ' and posts'} ({len(text)} characters)")
        return True
    except Exception as e:
        print(f"[home] the {kind} could not go to Home ({e}); it posts")
        return False


def _home_push(fe, kind: str) -> None:
    """The one push for a report on Home: while the Briefings switch is on,
    held until the owner's quiet hours end when the switch says so, and
    dropped when Today shows on one of his devices before then."""
    settings = getattr(fe, "push_settings", None)
    if settings is not None and not settings.briefings:
        return
    title, line = HOME_PUSH[kind]
    at = None
    quiet_end = getattr(fe, "_quiet_end", None)
    if settings is not None and settings.quiet == "queue" and callable(quiet_end):
        at = quiet_end()
    # the tap opens the report itself on Today; Today in view before the
    # end of quiet hours drops the held push (WebFrontend.web_seen, HOME_TAG)
    fe.notify(title, line, f"{fe.app_url()}#/home/{kind}", HOME_TAG, at=at,
              wait=bool(getattr(fe, "writer_only", False)))


# ── Public API ────────────────────────────────────────────────────────

def post(channel_key: str, text: str, *, blocks: Optional[list] = None,
         priority: str = "normal", _bypass_quiet: bool = False,
         diagnostic: bool = False, light: str = "", home: str = "",
         conversation_id: str = "", message_id: str = "", notice: str = "") -> bool | str:
    """Post a message to the configured chat platform.

    If `text` contains `SPLIT_MARKER`, splits into multiple top-level
    messages and posts them sequentially. Otherwise posts as a single
    message.

    `diagnostic=True` marks one of the bot's own checks and reports: while
    debug mode is off (diagnostics_on) it reaches no frontend and no
    quiet-hours queue, and the call returns True. A held one carries the
    mark, so a flush after debug mode went off drops it.

    `light` names an alert the web chat's status light can carry
    (LIGHT_KINDS): on the web chat it goes to the light (and in debug mode
    to the health room as well, the log) and the call returns True; when
    the light cannot take it, it posts. A scheduled run's status line
    (`notice="run:<job>"`) that Home does not carry goes to the light as an
    event, and an alert under the health key that names no kind as a
    notice while the health room is hidden.

    `home` names a report Home carries (HOME_KINDS): on the web chat Home
    keeps a copy and it posts too (home_place "both"), or with "home" it
    goes to Home alone and the call returns True; when Home cannot take it,
    it posts.

    `conversation_id` names the mail conversation a post is about (a
    priority alert), `message_id` the message: on the web chat it goes into
    the thread that conversation already has in the channel, or nowhere when
    that thread carries the message (item_threads, _send_item).

    `notice` names one of the system's own notices (system_notices.KINDS:
    `priority`, `run:<job>`, `held`): on the web chat the thread it lands
    in is recorded, and once the notice is settled (its mail handled, a
    later clean run of its job, its age) it stops counting as unread. An
    alert for the light that posts instead is recorded as `light:<kind>`.

    `priority`: "normal" or "urgent". When the user is in local quiet hours
    (see quiet_hours.py / travel mode), a deferrable post is HELD in a queue
    and delivered as one digest after quiet hours end, rather than buzzing
    the phone at night. `_bypass_quiet=True` skips the gate (used by the
    quiet-hours flush itself, and any caller that must post immediately);
    a mail digest key (DIGEST_KEYS) always skips it.

    Returns True if every part posted successfully OR if the post was
    deferred (so cron jobs / plugin-state commits treat a deferral as a
    successful handoff). Returns False on a real send failure. A post
    that went out on the web chat returns the key of the thread it opened
    instead of True (a non-empty str): truthy wherever True is.
    """
    if diagnostic and not diagnostics_on():
        return _withheld(channel_key, text)
    if light and light_carries(light):
        # A diagnostic report (an event kind) goes where debug mode shows
        # diagnostics: the health room of its own, the log. On the light it
        # would be a second copy beside the warnings, and a fault it reports
        # has a condition of its own (the record of scheduled runs, the
        # breakers). With no such room it goes to the light, as before, so
        # no report is lost.
        routine = diagnostic and light in LIGHT_EVENT_KINDS
        if routine and _health_log(text):
            return True
        if _light(light, text):
            if not routine:
                _health_log(text)
            return True
        notice = notice or f"light:{light}"
    place = home_place(home) if home else ""
    if place == "home" and _home(home, text):
        return True
    if place == "both":
        _home(home, text, push=False)
    run = notice if notice.startswith("run:") else ""
    if run and light_carries(run) and _light(run, text):
        _health_log(text)
        return True
    if channel_key == HEALTH_KEY and not light and not diagnostic and _health_hidden() \
            and _light(LIGHT_UNNAMED, text):
        return True
    if not _bypass_quiet and channel_key not in DIGEST_KEYS:
        try:
            import quiet_hours
            if quiet_hours.should_defer(priority):
                quiet_hours.defer(channel_key, text, priority,
                                  **({"diagnostic": True} if diagnostic else {}))
                print(f"[quiet-hours] held post to '{channel_key}' "
                      f"(priority={priority}); will deliver after quiet hours")
                return True
        except Exception as e:
            # Fail open: if the gate errors, deliver normally.
            print(f"[quiet-hours] gate skipped ({e})")

    if SPLIT_MARKER in text:
        parts = [p.strip() for p in text.split(SPLIT_MARKER)]
        parts = [p for p in parts if p]
    else:
        parts = [text]

    name = frontend_name()
    if channel_key in DIGEST_KEYS:
        sent = _send_digest(channel_key, parts)
        if sent is None:
            print(f"WARNING: no digest channel on the {name} chat for '{channel_key}' "
                  "(on Slack, a `mail-digest` webhook); nothing posted")
        return sent or False
    if channel_key.startswith(ROOM_KEY_PREFIX) and name != "memory":
        return _send_room(channel_key, parts)
    if name == "slack":
        return _send_slack(channel_key, parts, blocks)
    if name == "web":
        if conversation_id:
            return _send_item(channel_key, parts, conversation_id, message_id, notice)
        return _send_web(channel_key, parts, notice=notice)
    if name == "memory":
        for i, part in enumerate(parts):
            MEMORY_POSTS.append((channel_key, part,
                                 blocks if blocks and i == len(parts) - 1 else None))
        return True
    print(f"WARNING: unknown chat frontend {name!r}; nothing posted")
    return False


def scheduling_channel_key() -> str:
    """The channel key for scheduling output: "scheduling" when that
    channel is configured (on the web chat alone, also while its
    Scheduling channel is on), else the main EA channel."""
    name = frontend_name()
    if name == "slack":
        return "scheduling" if _load_webhooks().get("scheduling") else "ea-assistant"
    if name == "web":
        on = _web_target("scheduling") or _ea_config().web_sched_on(_chat_cfg())
        return "scheduling" if on else "ea-assistant"
    return "ea-assistant"


def health_channel_key() -> str:
    """The channel key for health and boundary checks (sentinel, the boundary
    audit, the outbound-web and preference-rule reviews): "health" when that
    channel is configured, else the main EA channel."""
    name = frontend_name()
    if name == "slack":
        return "health" if _load_webhooks().get("health") else "ea-assistant"
    if name == "web":
        return "health" if _web_target("health") else "ea-assistant"
    return "ea-assistant"


def post_as_bot(channel: str, text: str, *, token: Optional[str] = None,
                log=None) -> bool:
    """Post text to a channel with the bot's own credentials.

    Slack: a bearer POST to chat.postMessage with {"channel", "text"};
    `token` defaults to SLACK_BOT_TOKEN in the environment, and a missing
    token or channel posts nothing. The web chat: `channel` is ignored
    and the text goes to the EA channel unless `web.notify` names another
    for "ea-assistant". `log`,
    when given, is called with a one-line reason on failure. Returns True when the
    platform accepted the message.
    """
    def _fail(detail: str) -> bool:
        if log is not None:
            log(detail)
        return False

    name = frontend_name()
    if name == "slack":
        token = token if token is not None else os.environ.get("SLACK_BOT_TOKEN", "")
        if not token or not channel:
            return _fail("missing SLACK_BOT_TOKEN or channel")
        try:
            resp = requests.post(
                SLACK_POST_URL,
                headers={"Authorization": f"Bearer {token}"},
                json={"channel": channel, "text": text},
                timeout=10,
            )
        except Exception as e:
            return _fail(f"error: {e}")
        try:
            accepted = bool(resp.ok and resp.json().get("ok"))
        except Exception:
            accepted = False
        return True if accepted else _fail(str(getattr(resp, "text", ""))[:120])
    if name == "web":
        return True if _send_web("ea-assistant", [text]) else _fail("web chat post failed")
    if name == "memory":
        MEMORY_POSTS.append((channel, text, None))
        return True
    return _fail(f"unknown chat frontend {name!r}")


def llm_tool_grants() -> str:
    """Extra tool names the LLM gets on the configured platform, comma
    separated; "" when there are none. No client is built."""
    return SLACK_LLM_GRANTS if frontend_name() == "slack" else ""


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="Chat notifier")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("llm-grants", help="print the LLM tool grants for the configured frontend")
    p = sub.add_parser("post", help="post a message through the notifier")
    p.add_argument("--key", required=True, help="channel key, e.g. personal or ea-assistant")
    p.add_argument("--text", required=True)
    p.add_argument("--priority", default="normal", choices=("normal", "urgent"))
    p.add_argument("--bypass-quiet", action="store_true")
    p.add_argument("--diagnostic", action="store_true",
                   help="one of the bot's own reports: posted only in debug mode")
    p.add_argument("--light", default="", choices=("",) + LIGHT_KINDS,
                   help="an alert or report the web chat's status light carries")
    p.add_argument("--home", default="", choices=("",) + HOME_KINDS,
                   help="a report Home carries on the web chat instead of a post")
    d = sub.add_parser("debug", help="say whether debug mode is on, or turn it on or off "
                                     "(writes the owner-private chat.json)")
    d.add_argument("state", nargs="?", choices=("on", "off"))
    a = ap.parse_args(argv)
    if a.cmd == "llm-grants":
        print(llm_tool_grants())
        return 0
    if a.cmd == "debug":
        if a.state:
            try:
                import web_notify_settings
            except ImportError:
                from preprocessor import web_notify_settings
            try:
                web_notify_settings.save_debug(a.state == "on", {"credential": "command line"})
            except ValueError as e:
                print(e)
                return 1
        print(f"Debug mode is {'on' if diagnostics_on() else 'off'}.")
        return 0
    return 0 if post(a.key, a.text, priority=a.priority, _bypass_quiet=a.bypass_quiet,
                     diagnostic=a.diagnostic, light=a.light, home=a.home) else 1


if __name__ == "__main__":
    sys.exit(main())
